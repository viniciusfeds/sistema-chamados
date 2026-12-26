"""NF-e de compra direto da SEFAZ: Distribuição de DF-e de interesse e Manifestação do Destinatário (Ambiente Nacional).

Fluxo: a cada hora pergunta ao Ambiente Nacional se há documentos novos para o CNPJ (pelo último NSU). Chega o resumo
da nota (resNFe); com a "Ciência da operação" (evento 210210) a SEFAZ libera o XML completo (procNFe), que é baixado
pela chave. As notas ficam em Compras → Notas da SEFAZ para lançar como compra, ignorar ou manifestar.

Regras da SEFAZ respeitadas: depois de "nenhum documento" (137) ou de "consumo indevido" (656) só consulta de novo
depois de 1 hora; continua do último NSU recebido.
"""
import base64
import gzip
import logging
import ssl
import urllib.error
import urllib.request
from datetime import date, datetime, timedelta, timezone

from lxml import etree
from sqlalchemy import select

from . import config
from .models import Compra, DistDFeControle, NotaRecebida
from .nfe import NS, ErroNfe, FUSO, _dig, _limpo, _sub, _t, assinar, conferir_assinatura

log = logging.getLogger("nexus.nfe_dist")

URL_DIST = {"producao": "https://www1.nfe.fazenda.gov.br/NFeDistribuicaoDFe/NFeDistribuicaoDFe.asmx",
            "homologacao": "https://hom1.nfe.fazenda.gov.br/NFeDistribuicaoDFe/NFeDistribuicaoDFe.asmx"}
URL_EVENTO = {"producao": "https://www.nfe.fazenda.gov.br/NFeRecepcaoEvento4/NFeRecepcaoEvento4.asmx",
              "homologacao": "https://hom1.nfe.fazenda.gov.br/NFeRecepcaoEvento4/NFeRecepcaoEvento4.asmx"}
WSDL_DIST = "http://www.portalfiscal.inf.br/nfe/wsdl/NFeDistribuicaoDFe"
WSDL_EVENTO = "http://www.portalfiscal.inf.br/nfe/wsdl/NFeRecepcaoEvento4"
EVENTOS = {  # manifestação: (tpEvento, descEvento — sem acento, como o leiaute pede)
    "ciencia": ("210210", "Ciencia da Operacao"),
    "confirmada": ("210200", "Confirmacao da Operacao"),
    "desconhecida": ("210220", "Desconhecimento da Operacao"),
    "nao_realizada": ("210240", "Operacao nao Realizada"),
}
ESPERA = timedelta(hours=1)
MAX_LOTES = 10                 # lotes de até 50 documentos por rodada
MAX_DOWNLOADS = 20             # XMLs completos baixados por rodada
SITUACAO = {"1": "autorizada", "2": "denegada", "3": "cancelada"}


def _agora():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def ambiente() -> str:
    return config.NFE_DIST if config.NFE_DIST in ("producao", "homologacao") else "desligado"


def ligado() -> bool:
    return ambiente() != "desligado"


# ------------------------------------------------------------------ transporte (trocado nos testes)
def _post(url: str, acao: str, envelope: str, timeout=60) -> bytes:
    from . import icpbrasil

    def chamar():
        req = urllib.request.Request(url, data=envelope.encode("utf-8"), method="POST", headers={
            "Content-Type": f'application/soap+xml; charset=utf-8; action="{acao}"'})
        with urllib.request.urlopen(req, timeout=timeout, context=icpbrasil.contexto()) as r:
            return r.read()

    try:
        try:
            return chamar()
        except urllib.error.URLError as e:
            if "CERTIFICATE_VERIFY_FAILED" not in str(e) or not icpbrasil.corrigir_verificacao(url):
                raise
            return chamar()
    except urllib.error.HTTPError as e:
        raise ErroNfe(f"SEFAZ (Ambiente Nacional) respondeu HTTP {e.code}: {e.read()[:300].decode('utf-8', 'replace')}")
    except (urllib.error.URLError, OSError, ssl.SSLError, ValueError) as e:
        if "CERTIFICATE_VERIFY_FAILED" in str(e):
            from urllib.parse import urlparse
            raise ErroNfe(f"Não consegui confirmar o certificado de segurança de {urlparse(url).hostname} (a cadeia "
                          "não fechou numa autoridade confiável). Tento de novo sozinho na próxima hora.")
        raise ErroNfe(f"Sem conexão com a SEFAZ (Ambiente Nacional): {e}")


def _envelope(corpo: str) -> str:
    return ('<?xml version="1.0" encoding="utf-8"?><soap12:Envelope xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance" '
            'xmlns:xsd="http://www.w3.org/2001/XMLSchema" xmlns:soap12="http://www.w3.org/2003/05/soap-envelope">'
            f'<soap12:Body>{corpo}</soap12:Body></soap12:Envelope>')


def _primeiro(resp: bytes, tag: str):
    try:
        r = etree.fromstring(resp, etree.XMLParser(resolve_entities=False, no_network=True))
    except etree.XMLSyntaxError:
        raise ErroNfe("Resposta da SEFAZ ilegível.")
    el = r.find(f".//{{{NS}}}{tag}")
    if el is None:
        raise ErroNfe("Resposta da SEFAZ sem conteúdo.")
    return el


def _cnpj() -> str:
    c = _dig(config.EMPRESA_CNPJ)
    if len(c) != 14:
        raise ErroNfe("Informe o CNPJ da empresa em Configurações.")
    return c


def _dist(amb: str, filho: str) -> etree._Element:
    """Chama nfeDistDFeInteresse com distNSU ou consChNFe e devolve o retDistDFeInt."""
    msg = (f'<distDFeInt xmlns="{NS}" versao="1.01"><tpAmb>{"1" if amb == "producao" else "2"}</tpAmb>'
           f'<cUFAutor>35</cUFAutor><CNPJ>{_cnpj()}</CNPJ>{filho}</distDFeInt>')
    corpo = f'<nfeDistDFeInteresse xmlns="{WSDL_DIST}"><nfeDadosMsg>{msg}</nfeDadosMsg></nfeDistDFeInteresse>'
    return _primeiro(_post(URL_DIST[amb], f"{WSDL_DIST}/nfeDistDFeInteresse", _envelope(corpo)), "retDistDFeInt")


def _docs(ret) -> list[tuple[str, str, bytes]]:
    """(NSU, schema, xml) de cada docZip (base64 + gzip)."""
    out = []
    for dz in ret.findall(f".//{{{NS}}}docZip"):
        try:
            out.append((dz.get("NSU") or "", dz.get("schema") or "", gzip.decompress(base64.b64decode(dz.text or ""))))
        except (ValueError, OSError):
            log.warning("docZip ilegível (NSU %s)", dz.get("NSU"))
    return out


# ------------------------------------------------------------------ guardar os documentos
def _data(txt):
    try:
        return date.fromisoformat((txt or "")[:10])
    except ValueError:
        return None


def _centavos(txt):
    try:
        return round(float(txt) * 100)
    except (TypeError, ValueError):
        return 0


def _nota(db, chave) -> NotaRecebida:
    n = db.scalar(select(NotaRecebida).where(NotaRecebida.chave == chave))
    if not n:
        n = NotaRecebida(chave=chave, status="resumo", valor=0, tentativas_xml=0)
        db.add(n)
        # já lançada à mão pelo XML? liga as duas
        c = db.scalar(select(Compra).where(Compra.nf_chave == chave, Compra.status != "cancelada"))
        if c:
            n.compra_id, n.status = c.id, "lancada"
    return n


def guardar(db, nsu: str, schema: str, xml: bytes):
    """Processa um documento da distribuição. Devolve a NotaRecebida mexida (ou None)."""
    parser = etree.XMLParser(resolve_entities=False, no_network=True, huge_tree=False, remove_comments=True)
    try:
        raiz = etree.fromstring(xml, parser)
    except etree.XMLSyntaxError:
        return None
    nome = etree.QName(raiz).localname
    if nome == "resNFe":
        chave = _t(raiz, "chNFe")
        if len(chave) != 44:
            return None
        n = _nota(db, chave)
        n.nsu = n.nsu or nsu
        n.emitente_doc = _t(raiz, "CNPJ") or _t(raiz, "CPF")
        n.emitente_nome = _t(raiz, "xNome")[:160]
        n.emitente_ie = _t(raiz, "IE")[:20] or None
        n.emissao = _data(_t(raiz, "dhEmi"))
        n.valor = _centavos(_t(raiz, "vNF"))
        n.tipo_nf = _t(raiz, "tpNF")[:1] or None
        n.situacao = SITUACAO.get(_t(raiz, "cSitNFe"), n.situacao or "autorizada")
        n.numero = n.numero or str(int(chave[25:34]))
        return n
    if nome in ("nfeProc", "NFe"):
        from . import compras
        try:
            d = compras.ler_nfe(xml)
        except compras.ErroCompra:
            return None
        if len(d["chave"]) != 44:
            return None
        n = _nota(db, d["chave"])
        n.nsu = n.nsu or nsu
        n.xml = xml.decode("utf-8", "replace")
        n.numero, n.emissao, n.valor = d["numero"] or n.numero, d["emissao"] or n.emissao, d["total"] or n.valor
        n.emitente_doc = _dig(d["emitente"]["cnpj"]) or n.emitente_doc
        n.emitente_nome = (d["emitente"]["nome"] or n.emitente_nome or "")[:160]
        n.emitente_ie = d["emitente"]["ie"] or n.emitente_ie
        if n.status == "resumo":
            n.status = "completa"
        n.erro = None
        return n
    if nome in ("resEvento", "procEventoNFe"):
        chave, tipo = _t(raiz, "chNFe"), _t(raiz, "tpEvento")
        n = db.scalar(select(NotaRecebida).where(NotaRecebida.chave == chave)) if chave else None
        if n and tipo in ("110111", "110112"):        # cancelamento pelo emitente
            n.situacao = "cancelada"
        return n
    return None


# ------------------------------------------------------------------ consultas
def _controle(db, amb) -> DistDFeControle:
    c = db.scalar(select(DistDFeControle).where(DistDFeControle.ambiente == amb))
    if not c:
        c = DistDFeControle(ambiente=amb, ult_nsu="0" * 15)
        db.add(c)
        db.flush()
    cnpj = _dig(config.EMPRESA_CNPJ)
    if c.cnpj and cnpj and c.cnpj != cnpj:      # trocou a empresa: recomeça
        c.ult_nsu, c.max_nsu, c.proxima = "0" * 15, None, None
    c.cnpj = cnpj or c.cnpj
    return c


def buscar(db) -> dict:
    """Uma rodada: novos documentos pelo NSU, ciência automática e download dos XMLs liberados."""
    amb = ambiente()
    if amb == "desligado":
        raise ErroNfe("A busca de notas na SEFAZ está desligada (Configurações → Compras).")
    c = _controle(db, amb)
    agora = _agora()
    res = {"novas": 0, "ciencia": 0, "baixadas": 0, "msg": ""}
    if c.proxima and agora < c.proxima:          # a SEFAZ bloqueia por 1 hora quem consulta antes
        res["msg"] = (f"A SEFAZ só aceita uma nova consulta às "
                      f"{c.proxima.replace(tzinfo=timezone.utc).astimezone(FUSO):%H:%M}.")
        _depois(db, res)
        db.commit()
        return res
    antes = {x for x in db.scalars(select(NotaRecebida.chave)).all()}
    for _ in range(MAX_LOTES):
        ret = _dist(amb, f"<distNSU><ultNSU>{c.ult_nsu}</ultNSU></distNSU>")
        cstat, motivo = _t(ret, "cStat"), _t(ret, "xMotivo")
        c.ultima, c.resultado = agora, f"{cstat}: {motivo}"[:300]
        if cstat == "138":
            for nsu, schema, xml in _docs(ret):
                guardar(db, nsu, schema, xml)
            c.ult_nsu = _t(ret, "ultNSU") or c.ult_nsu
            c.max_nsu = _t(ret, "maxNSU") or c.max_nsu
            db.flush()
            if c.ult_nsu >= (c.max_nsu or c.ult_nsu):
                c.proxima = agora + ESPERA
                break
            continue
        if cstat == "137":                       # nada novo
            c.ult_nsu = _t(ret, "ultNSU") or c.ult_nsu
            c.max_nsu = _t(ret, "maxNSU") or c.max_nsu
            c.proxima = agora + ESPERA
            break
        if cstat == "656":                       # consumo indevido: espera 1 hora
            c.ult_nsu = _t(ret, "ultNSU") or c.ult_nsu
            c.proxima = agora + ESPERA
            db.commit()
            raise ErroNfe(f"A SEFAZ pediu para esperar 1 hora (656: {motivo}).")
        c.proxima = agora + ESPERA
        db.commit()
        raise ErroNfe(f"SEFAZ: {cstat} — {motivo}")
    novas = set(db.scalars(select(NotaRecebida.chave)).all()) - antes
    res["novas"] = len(novas)
    _depois(db, res)
    db.commit()
    if novas:
        try:
            from . import avisos
            n_ = db.scalars(select(NotaRecebida).where(NotaRecebida.chave.in_(novas))).all()
            avisos.avisar_equipe(f"[Compras] {len(n_)} nota(s) nova(s) contra o CNPJ da empresa",
                                 "\n".join(f"- {x.emitente_nome} · NF {x.numero} · R$ {x.valor / 100:.2f}".replace(".", ",")
                                           for x in n_)
                                 + f"\n\n{config.URL_PUBLICA or ''}/compras/notas-sefaz\n")
        except Exception:  # noqa: BLE001
            pass
    return res


def _depois(db, res):
    """Ciência automática nas notas que só têm o resumo e download dos XMLs já liberados."""
    pend = db.scalars(select(NotaRecebida).where(NotaRecebida.status == "resumo", NotaRecebida.situacao == "autorizada")
                      .order_by(NotaRecebida.id)).all()
    for n in pend:
        if config.NFE_DIST_CIENCIA and not n.manifestacao:
            try:
                manifestar(db, n, "ciencia")
                res["ciencia"] += 1
            except ErroNfe as e:
                n.erro = str(e)[:300]
    baixar = [n for n in pend if n.manifestacao and n.tentativas_xml < 12][:MAX_DOWNLOADS]
    for n in baixar:
        try:
            if baixar_xml(db, n):
                res["baixadas"] += 1
        except ErroNfe as e:
            n.erro = str(e)[:300]
            break


def baixar_xml(db, n) -> bool:
    """Pede o XML completo pela chave (depois da ciência)."""
    amb = ambiente()
    n.tentativas_xml = (n.tentativas_xml or 0) + 1
    ret = _dist(amb, f"<consChNFe><chNFe>{n.chave}</chNFe></consChNFe>")
    cstat = _t(ret, "cStat")
    if cstat == "138":
        for nsu, schema, xml in _docs(ret):
            guardar(db, nsu, schema, xml)
        return n.xml is not None
    if cstat == "656":
        raise ErroNfe(f"A SEFAZ pediu para esperar 1 hora (656: {_t(ret, 'xMotivo')}).")
    n.erro = f"{cstat}: {_t(ret, 'xMotivo')}"[:300] if cstat != "137" else "XML ainda não liberado pela SEFAZ."
    return False


def manifestar(db, n, tipo: str, justificativa: str = ""):
    """Manifestação do destinatário (evento no Ambiente Nacional, cOrgao 91)."""
    if tipo not in EVENTOS:
        raise ErroNfe("Manifestação inválida.")
    amb = ambiente()
    if amb == "desligado":
        raise ErroNfe("A busca de notas na SEFAZ está desligada.")
    just = _limpo(justificativa, 255)
    if tipo == "nao_realizada" and len(just) < 15:
        raise ErroNfe("Explique por que a operação não foi realizada (pelo menos 15 caracteres).")
    cod, desc = EVENTOS[tipo]
    ident = f"ID{cod}{n.chave}01"
    ev = etree.Element(f"{{{NS}}}evento", nsmap={None: NS}, versao="1.00")
    inf = _sub(ev, "infEvento", Id=ident)
    _sub(inf, "cOrgao", "91")
    _sub(inf, "tpAmb", "1" if amb == "producao" else "2")
    _sub(inf, "CNPJ", _cnpj())
    _sub(inf, "chNFe", n.chave)
    _sub(inf, "dhEvento", (datetime.now(FUSO) - timedelta(minutes=1)).replace(microsecond=0).isoformat())
    _sub(inf, "tpEvento", cod)
    _sub(inf, "nSeqEvento", "1")
    _sub(inf, "verEvento", "1.00")
    det = _sub(inf, "detEvento", versao="1.00")
    _sub(det, "descEvento", desc)
    if tipo == "nao_realizada":
        _sub(det, "xJust", just)
    ev = assinar(ev, ident)
    texto = etree.tostring(ev, encoding="unicode")
    conferir_assinatura(texto)
    env = f'<envEvento xmlns="{NS}" versao="1.00"><idLote>{n.id or 1}</idLote>{texto}</envEvento>'
    corpo = f'<nfeDadosMsg xmlns="{WSDL_EVENTO}">{env}</nfeDadosMsg>'
    r = _primeiro(_post(URL_EVENTO[amb], f"{WSDL_EVENTO}/nfeRecepcaoEvento", _envelope(corpo)), "retEnvEvento")
    ret = r.find(f".//{{{NS}}}retEvento")
    cstat = _t(ret, "cStat") if ret is not None else _t(r, "cStat")
    motivo = (_t(ret, "xMotivo") if ret is not None else "") or _t(r, "xMotivo")
    if cstat not in ("135", "136", "573"):        # 573 = já registrado antes (duplicidade)
        raise ErroNfe(f"{cstat}: {motivo}")
    n.manifestacao, n.manifestado_em, n.erro = tipo, _agora(), None
    if tipo == "desconhecida":
        n.status = "desconhecida"
    elif tipo == "nao_realizada":
        n.status, n.justificativa = "nao_realizada", just
    return n


def processar(db):
    """Chamado pelo laço do monitor: roda quando ligado e já passou a hora de espera."""
    if not ligado():
        return None
    from . import certificado
    if not certificado.bruto() or not _dig(config.EMPRESA_CNPJ):
        return None
    c = db.scalar(select(DistDFeControle).where(DistDFeControle.ambiente == ambiente()))
    if c and c.proxima and _agora() < c.proxima:
        return None
    try:
        return buscar(db)
    except ErroNfe as e:
        log.warning("Busca de notas na SEFAZ: %s", e)
        return None
