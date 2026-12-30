"""NF-e modelo 55, leiaute 4.00, para a SEFAZ-SP (Simples Nacional, venda de mercadoria).

Monta o XML, assina (XMLDSig RSA-SHA1, C14N — padrão da NF-e) com o certificado A1, envia síncrono
(NFeAutorizacao4, indSinc=1) por SOAP 1.2 com mTLS e guarda o nfeProc (NF-e + protocolo).
Também: consulta pela chave, cancelamento (evento 110111) e status do serviço.
"""
import base64
import copy
import hashlib
import logging
import random
import re
import ssl
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

from lxml import etree

from . import certificado, config
log = logging.getLogger("nexus.nfe")

NS = "http://www.portalfiscal.inf.br/nfe"
DS = "http://www.w3.org/2000/09/xmldsig#"
C14N = "http://www.w3.org/TR/2001/REC-xml-c14n-20010315"
WSDL = "http://www.portalfiscal.inf.br/nfe/wsdl/"
FUSO = timezone(timedelta(hours=-3))
CUF = {"SP": "35"}
HOST = {"producao": "https://nfe.fazenda.sp.gov.br/ws/", "homologacao": "https://homologacao.nfe.fazenda.sp.gov.br/ws/"}
SERVICOS = {  # nome do serviço: (arquivo .asmx, ação SOAP)
    "autorizacao": ("nfeautorizacao4.asmx", "NFeAutorizacao4", "nfeAutorizacaoLote"),
    "ret_autorizacao": ("nferetautorizacao4.asmx", "NFeRetAutorizacao4", "nfeRetAutorizacaoLote"),
    "consulta": ("nfeconsultaprotocolo4.asmx", "NFeConsultaProtocolo4", "nfeConsultaNF"),
    "status": ("nfestatusservico4.asmx", "NFeStatusServico4", "nfeStatusServicoNF"),
    "evento": ("nferecepcaoevento4.asmx", "NFeRecepcaoEvento4", "nfeRecepcaoEvento"),
    "inutilizacao": ("nfeinutilizacao4.asmx", "NFeInutilizacao4", "nfeInutilizacaoNF"),
}
UFS = ("AC", "AL", "AM", "AP", "BA", "CE", "DF", "ES", "GO", "MA", "MG", "MS", "MT", "PA", "PB", "PE", "PI", "PR",
       "RJ", "RN", "RO", "RR", "RS", "SC", "SE", "SP", "TO")
COND_USO_CCE = ("A Carta de Correcao e disciplinada pelo paragrafo 1o-A do art. 7o do Convenio S/N, de 15 de dezembro "
                "de 1970 e pode ser utilizada para regularizacao de erro ocorrido na emissao de documento fiscal, "
                "desde que o erro nao esteja relacionado com: I - as variaveis que determinam o valor do imposto tais "
                "como: base de calculo, aliquota, diferenca de preco, quantidade, valor da operacao ou da prestacao; "
                "II - a correcao de dados cadastrais que implique mudanca do remetente ou do destinatario; III - a "
                "data de emissao ou de saida.")
CCE_MAX = 20
DEST_HOMOLOGACAO = "NF-E EMITIDA EM AMBIENTE DE HOMOLOGACAO - SEM VALOR FISCAL"
CSOSN_OPCOES = {"102": "102 – Tributada pelo Simples sem permissão de crédito",
                "103": "103 – Isenção do ICMS no Simples para faixa de receita",
                "300": "300 – Imune", "400": "400 – Não tributada pelo Simples",
                "500": "500 – ICMS cobrado anteriormente por ST ou antecipação"}
ORIGENS = {"0": "0 – Nacional", "1": "1 – Estrangeira (importação direta)", "2": "2 – Estrangeira (mercado interno)",
           "3": "3 – Nacional, conteúdo importado > 40%", "5": "5 – Nacional, conteúdo importado ≤ 40%",
           "8": "8 – Nacional, conteúdo importado > 70%"}
PAGAMENTOS = {"15": "Boleto", "17": "PIX", "01": "Dinheiro", "03": "Cartão de crédito", "04": "Cartão de débito",
              "16": "Depósito bancário", "18": "Transferência bancária", "90": "Sem pagamento", "99": "Outros"}
DE_FORMA = {"pix": "17", "boleto": "15", "transferencia": "18", "dinheiro": "01", "cartao": "03", "outro": "99"}
MOTIVO_CANCELAMENTO_MIN = 15
URL_TESTE = ""          # testes automáticos trocam _soap


class ErroNfe(Exception):
    pass


def ambiente() -> str:
    return config.NFE_AMBIENTE if config.NFE_AMBIENTE in ("homologacao", "producao") else "desligado"


def ligado() -> bool:
    return ambiente() != "desligado"


def _dig(s) -> str:
    return re.sub(r"\D", "", str(s or ""))


def _limpo(s, n) -> str:
    """Texto como o leiaute pede: sem quebras, sem espaços duplos e sem espaço no começo/fim (também depois de
    cortar no tamanho máximo — um espaço no fim derruba o XML com 225 'Falha no Schema')."""
    s = re.sub(r"[\x00-\x1f\x7f]", " ", str(s or ""))
    s = "".join(_latin1(c) for c in s)
    return " ".join(s.split())[:n].strip()


_TROCAS = {"\u2013": "-", "\u2014": "-", "\u2012": "-", "\u2010": "-", "\u2011": "-", "\u2212": "-",
           "\u2018": "'", "\u2019": "'", "\u201a": "'", "\u201b": "'", "\u201c": '"', "\u201d": '"',
           "\u201e": '"', "\u2026": "...", "\u2022": "-", "\u00a0": " ", "\u2009": " ", "\u202f": " ",
           "\u2122": "TM", "\u20ac": "EUR", "\u2033": '"', "\u2032": "'", "\u00ad": ""}


def _latin1(c: str) -> str:
    """O leiaute só aceita letras até U+00FF: travessão, aspas curvas, reticências etc. viram o equivalente simples
    (o Word e os sites de fornecedor colocam esses caracteres nas descrições)."""
    if ord(c) <= 0xFF:
        return c
    if c in _TROCAS:
        return _TROCAS[c]
    import unicodedata
    base = unicodedata.normalize("NFKD", c)
    base = "".join(x for x in base if ord(x) <= 0xFF and not unicodedata.combining(x))
    return base or ""


_RE_EMAIL = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")


def _email(v) -> str:
    """Primeiro e-mail válido do campo (o cadastro às vezes tem vários, separados por ; , ou espaço)."""
    m = _RE_EMAIL.search(v or "")
    return m.group(0)[:60] if m and len(m.group(0)) <= 60 else ""


XSD_DIR = Path(__file__).resolve().parent / "xsd" / "nfe"
_esquemas = {}
NOMES_CAMPO = {"xProd": "descrição do produto", "xNome": "nome / razão social", "xLgr": "rua", "nro": "número",
               "xCpl": "complemento", "xBairro": "bairro", "cMun": "código IBGE do município", "xMun": "município",
               "UF": "UF", "CEP": "CEP", "fone": "telefone", "email": "e-mail", "IE": "inscrição estadual",
               "CNPJ": "CNPJ", "CPF": "CPF", "NCM": "NCM", "CEST": "CEST", "CFOP": "CFOP", "uCom": "unidade",
               "uTrib": "unidade", "cProd": "código do produto", "qCom": "quantidade", "vUnCom": "valor unitário",
               "vProd": "valor do produto", "vDesc": "desconto", "infCpl": "informações complementares",
               "natOp": "natureza da operação", "xFant": "nome fantasia", "xContato": "contato do responsável técnico"}
PARTES = {"emit": "emitente (Configurações da empresa)", "dest": "destinatário (cadastro fiscal do cliente)",
          "infAdic": "informações complementares", "infRespTec": "responsável técnico (Configurações da empresa)",
          "ide": "identificação da nota", "pag": "pagamento", "total": "totais"}


def conferir_schema(texto: str, arquivo="nfe_v4.00.xsd"):
    """Confere o XML com o XSD oficial antes de enviar. Erro em português dizendo o campo e onde."""
    try:
        if arquivo not in _esquemas:
            _esquemas[arquivo] = etree.XMLSchema(etree.parse(str(XSD_DIR / arquivo)))
        esq = _esquemas[arquivo]
    except (OSError, etree.XMLSchemaParseError):
        log.warning("XSD da NF-e indisponível; seguindo sem conferir o leiaute")
        return
    doc = etree.fromstring(texto.encode("utf-8"), etree.XMLParser(resolve_entities=False, no_network=True))
    if esq.validate(doc):
        return
    msgs = []
    for err in list(esq.error_log)[:3]:
        try:
            achados = doc.xpath(err.path) if err.path else []
        except etree.XPathError:
            achados = []
        el = achados[0] if achados and isinstance(achados[0], etree._Element) else None
        if el is None:
            m = re.search(r"Element '(?:\{[^}]*\})?(\w+)'", err.message or "")
            msgs.append(NOMES_CAMPO.get(m.group(1), m.group(1)) if m else (err.message or "")[:120])
            continue
        campo, onde = etree.QName(el).localname, ""
        for anc in el.iterancestors():
            nome = etree.QName(anc).localname
            if nome == "det":
                onde = f"produto {anc.get('nItem') or ''}".strip()
                break
            if nome in PARTES:
                onde = PARTES[nome]
                break
        valor = (el.text or "").strip() if len(el) == 0 else ""
        falta = "Missing child" in (err.message or "")
        rot = NOMES_CAMPO.get(campo, campo)
        msgs.append(f"{rot}{' — ' + onde if onde else ''}" + (" (faltam campos)" if falta else
                    f" (valor: “{valor[:60]}”)" if valor else " (vazio)"))
    raise ErroNfe("O XML não passou no leiaute oficial da NF-e; nada foi enviado. Confira: " + "; ".join(msgs) + ".")


def _v2(centavos) -> str:
    return f"{centavos / 100:.2f}"


def _vun(vunit_centavos) -> str:
    """Valor unitário em reais com até 10 casas (qCom × vUnCom precisa bater com vProd)."""
    return f"{vunit_centavos / 100:.10f}"


def _q4(q) -> str:
    return f"{float(q):.4f}"


# ------------------------------------------------------------------ chave de acesso
def dv_chave(c43: str) -> str:
    peso, soma = 2, 0
    for d in reversed(c43):
        soma += int(d) * peso
        peso = 2 if peso == 9 else peso + 1
    r = soma % 11
    return "0" if r < 2 else str(11 - r)


def montar_chave(cuf, aamm, cnpj, serie, numero, cnf, tpemis="1", modelo="55") -> str:
    c = f"{cuf}{aamm}{cnpj.zfill(14)}{modelo}{serie:03d}{numero:09d}{tpemis}{cnf}"
    return c + dv_chave(c)


def novo_cnf(numero) -> str:
    while True:
        c = f"{random.SystemRandom().randint(0, 99999999):08d}"
        if c != f"{numero:08d}"[-8:]:
            return c


# ------------------------------------------------------------------ conferências
def pendencias(cf, itens) -> list[str]:
    falta = []
    if len(_dig(config.EMPRESA_CNPJ)) != 14:
        falta.append("CNPJ da empresa")
    if not _dig(config.EMPRESA_IE):
        falta.append("Inscrição Estadual da empresa (Configurações → Dados da empresa)")
    if len(_dig(config.EMPRESA_CEP)) != 8:
        falta.append("CEP da empresa")
    if (config.EMPRESA_UF or "SP").upper() != "SP":
        falta.append("emissão de NF-e disponível só para empresa de SP")
    if not certificado.bruto():
        falta.append("certificado A1")
    if not cf:
        falta.append("cliente (dados de faturamento)")
    else:
        if len(cf.documento or "") not in (11, 14):
            falta.append("CNPJ/CPF do cliente")
        if not cf.endereco_completo:
            falta.append("endereço completo do cliente (CEP, IBGE, rua, número, bairro)")
        elif (cf.uf or "").upper() not in UFS:
            falta.append("UF do cliente (venda para o exterior não é emitida pelo Nexus)")
    if not itens:
        falta.append("pelo menos um produto")
    for i, it in enumerate(itens, 1):
        if len(_dig(it.get("ncm"))) != 8:
            falta.append(f"NCM do item {i} ({it.get('descricao', '')[:30]})")
        if it.get("qtd", 0) <= 0 or it.get("vunit", 0) <= 0:
            falta.append(f"quantidade/valor do item {i}")
    return falta


def fora_do_estado(cf) -> bool:
    return bool(cf) and (cf.uf or "SP").upper() != (config.EMPRESA_UF or "SP").upper()


def ajustar_cfop(cfop: str, fora: bool, contribuinte: bool) -> str:
    """CFOP conforme o destino: 5xxx dentro do estado, 6xxx para outro estado (6107/6108 para não contribuinte)."""
    c = _dig(cfop)[:4] or "5102"
    if fora:
        if c[0] == "5":
            c = "6" + c[1:]
        if not contribuinte:
            c = {"6101": "6107", "6102": "6108"}.get(c, c)
        else:
            c = {"6107": "6101", "6108": "6102"}.get(c, c)
    elif c[0] == "6":
        c = {"6107": "5101", "6108": "5102"}.get(c, "5" + c[1:])
    return c


# ------------------------------------------------------------------ XML
def _sub(pai, tag, texto=None, ns=NS, **at):
    el = etree.SubElement(pai, f"{{{ns}}}{tag}", **at)
    if texto is not None:
        el.text = str(texto)
    return el


def _endereco(pai, tag, lgr, nro, cpl, bairro, cmun, xmun, uf, cep, fone):
    e = _sub(pai, tag)
    _sub(e, "xLgr", _limpo(lgr, 60))
    _sub(e, "nro", _limpo(nro, 60) or "SN")
    if cpl:
        _sub(e, "xCpl", _limpo(cpl, 60))
    _sub(e, "xBairro", _limpo(bairro, 60))
    _sub(e, "cMun", cmun)
    _sub(e, "xMun", _limpo(xmun, 60))
    _sub(e, "UF", uf.upper())
    _sub(e, "CEP", _dig(cep).zfill(8))
    _sub(e, "cPais", "1058")
    _sub(e, "xPais", "Brasil")
    f = _dig(fone)
    if f.startswith("55") and len(f) > 11:
        f = f[2:]
    if 6 <= len(f) <= 14:
        _sub(e, "fone", f)


def montar_nfe(n, agora=None) -> etree._Element:
    """NFe (sem assinatura) da NotaProduto `n` (com chave, número e itens já definidos)."""
    agora = (agora or datetime.now(FUSO)).astimezone(FUSO) - timedelta(minutes=1)
    homolog = n.ambiente != "producao"
    cf = n.cliente_fiscal
    raiz = etree.Element(f"{{{NS}}}NFe", nsmap={None: NS})
    inf = _sub(raiz, "infNFe", versao="4.00", Id=f"NFe{n.chave}")
    ide = _sub(inf, "ide")
    _sub(ide, "cUF", n.chave[:2])
    _sub(ide, "cNF", n.chave[35:43])
    _sub(ide, "natOp", _limpo(n.natureza, 60))
    _sub(ide, "mod", "55")
    _sub(ide, "serie", n.serie)
    _sub(ide, "nNF", n.numero)
    _sub(ide, "dhEmi", agora.replace(microsecond=0).isoformat())
    _sub(ide, "tpNF", "1")
    _sub(ide, "idDest", "2" if fora_do_estado(cf) else "1")
    _sub(ide, "cMunFG", _dig(config.EMPRESA_IBGE) or "3518800")
    _sub(ide, "tpImp", "1")
    _sub(ide, "tpEmis", "1")
    _sub(ide, "cDV", n.chave[-1])
    _sub(ide, "tpAmb", "2" if homolog else "1")
    _sub(ide, "finNFe", "1")
    _sub(ide, "indFinal", "1")                      # venda para uso/consumo do cliente
    _sub(ide, "indPres", "9")
    _sub(ide, "indIntermed", "0")
    _sub(ide, "procEmi", "0")
    _sub(ide, "verProc", f"NexusDesk {config.VERSAO}"[:20])
    # emitente
    em = _sub(inf, "emit")
    _sub(em, "CNPJ", _dig(config.EMPRESA_CNPJ))
    _sub(em, "xNome", _limpo(config.EMPRESA_RAZAO, 60))
    if config.EMPRESA_NOME:
        _sub(em, "xFant", _limpo(config.EMPRESA_NOME, 60))
    _endereco(em, "enderEmit", config.EMPRESA_LOGRADOURO, config.EMPRESA_NUMERO, config.EMPRESA_COMPLEMENTO,
              config.EMPRESA_BAIRRO, _dig(config.EMPRESA_IBGE) or "3518800", config.EMPRESA_MUNICIPIO,
              config.EMPRESA_UF or "SP", config.EMPRESA_CEP, config.EMPRESA_TELEFONE)
    _sub(em, "IE", _dig(config.EMPRESA_IE))
    _sub(em, "CRT", config.NFE_CRT)
    # destinatário
    de = _sub(inf, "dest")
    _sub(de, "CNPJ" if len(cf.documento) == 14 else "CPF", cf.documento)
    _sub(de, "xNome", DEST_HOMOLOGACAO if homolog else _limpo(cf.razao_social, 60))
    _endereco(de, "enderDest", cf.logradouro, cf.numero, cf.complemento, cf.bairro, cf.ibge, cf.municipio,
              cf.uf or "SP", cf.cep, cf.telefone)
    ie = _dig(cf.ie)
    _sub(de, "indIEDest", "1" if n.dest_contribuinte else "9")
    if n.dest_contribuinte:
        _sub(de, "IE", ie)
    email = _email(cf.email)
    if email:
        _sub(de, "email", email)
    # itens
    for k, it in enumerate(n.itens, 1):
        det = _sub(inf, "det", nItem=str(k))
        p = _sub(det, "prod")
        _sub(p, "cProd", _limpo(it.get("codigo") or f"ITEM{k}", 60))
        _sub(p, "cEAN", "SEM GTIN")
        _sub(p, "xProd", _limpo(it["descricao"], 120))
        _sub(p, "NCM", _dig(it["ncm"]))
        if _dig(it.get("cest")):
            _sub(p, "CEST", _dig(it["cest"]))
        _sub(p, "CFOP", _dig(it.get("cfop")) or config.NFE_CFOP_PADRAO)
        _sub(p, "uCom", _limpo(it.get("unidade") or "UN", 6))
        _sub(p, "qCom", _q4(it["qtd"]))
        _sub(p, "vUnCom", _vun(it["vunit"]))
        _sub(p, "vProd", _v2(it["vprod"]))
        _sub(p, "cEANTrib", "SEM GTIN")
        _sub(p, "uTrib", _limpo(it.get("unidade") or "UN", 6))
        _sub(p, "qTrib", _q4(it["qtd"]))
        _sub(p, "vUnTrib", _vun(it["vunit"]))
        if it.get("vdesc"):
            _sub(p, "vDesc", _v2(it["vdesc"]))
        _sub(p, "indTot", "1")
        imp = _sub(det, "imposto")
        if it.get("vtrib"):
            _sub(imp, "vTotTrib", _v2(it["vtrib"]))
        csosn = it.get("csosn") or config.NFE_CSOSN_PADRAO
        icms = _sub(_sub(imp, "ICMS"), "ICMSSN500" if csosn == "500" else "ICMSSN102")
        _sub(icms, "orig", it.get("origem") or "0")
        _sub(icms, "CSOSN", csosn)
        for trib, cst in (("PIS", "49"), ("COFINS", "49")):
            g = _sub(_sub(imp, trib), f"{trib}Outr")
            _sub(g, "CST", cst)
            _sub(g, "vBC", "0.00")
            _sub(g, f"p{trib}", "0.0000")
            _sub(g, f"v{trib}", "0.00")
    # totais
    tot = _sub(_sub(inf, "total"), "ICMSTot")
    vprod = sum(i["vprod"] for i in n.itens)
    vdesc = sum(i.get("vdesc") or 0 for i in n.itens)
    vtrib = sum(i.get("vtrib") or 0 for i in n.itens)
    for tag, v in (("vBC", 0), ("vICMS", 0), ("vICMSDeson", 0), ("vFCP", 0), ("vBCST", 0), ("vST", 0),
                   ("vFCPST", 0), ("vFCPSTRet", 0), ("vProd", vprod), ("vFrete", 0), ("vSeg", 0), ("vDesc", vdesc),
                   ("vII", 0), ("vIPI", 0), ("vIPIDevol", 0), ("vPIS", 0), ("vCOFINS", 0), ("vOutro", 0),
                   ("vNF", vprod - vdesc)):
        _sub(tot, tag, _v2(v))
    if vtrib:
        _sub(tot, "vTotTrib", _v2(vtrib))
    _sub(_sub(inf, "transp"), "modFrete", "9")
    pag = _sub(inf, "pag")
    dp = _sub(pag, "detPag")
    tpag = n.forma_pagamento or "15"
    if tpag != "90":
        _sub(dp, "indPag", "0" if tpag in ("01", "17", "04") else "1")
    _sub(dp, "tPag", tpag)
    if tpag == "99":
        _sub(dp, "xPag", "Outros")
    _sub(dp, "vPag", "0.00" if tpag == "90" else _v2(vprod - vdesc))
    if tpag in ("03", "04"):
        _sub(_sub(dp, "card"), "tpIntegra", "2")
    info = n.info_complementar or ""
    if info.strip():
        _sub(_sub(inf, "infAdic"), "infCpl", _limpo(info, 5000))
    rt = _sub(inf, "infRespTec")
    _sub(rt, "CNPJ", _dig(config.EMPRESA_CNPJ))
    _sub(rt, "xContato", _limpo(config.EMPRESA_RAZAO, 60))
    _sub(rt, "email", _email(config.EMPRESA_EMAIL) or "contato@tecnosit.com.br")
    fone = _dig(config.EMPRESA_TELEFONE)
    _sub(rt, "fone", (fone[2:] if fone.startswith("55") and len(fone) > 11 else fone) or "1100000000")
    return raiz


def _c14n(el) -> bytes:
    """C14N 1.0 inclusiva do elemento como na referência XMLDSig.

    O lxml canonicaliza um elemento que não é raiz com xmlns="" nos filhos (difere do padrão e da SEFAZ: 297);
    uma cópia como raiz leva os namespaces herdados e sai igual ao xmlsec."""
    return etree.tostring(copy.deepcopy(el), method="c14n", exclusive=False, with_comments=False)


def assinar(raiz, alvo_id: str):
    """Assina o elemento com Id=alvo_id; a Signature fica como último filho de `raiz` (padrão NF-e: RSA-SHA1)."""
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import padding
    cert = certificado.carregar()
    if not cert:
        raise ErroNfe("Envie o certificado A1 em Administração → Configurações.")
    chave, crt, _ = cert
    # Reler o XML: elementos criados sem namespace sob um pai com xmlns ficariam com xmlns="" na canonicalização,
    # e a SEFAZ (que lê o texto) calcularia outro digest -> rejeição 297.
    raiz = etree.fromstring(etree.tostring(raiz))
    alvo = next((e for e in raiz.iter() if e.get("Id") == alvo_id), None)
    digest = base64.b64encode(hashlib.sha1(_c14n(alvo)).digest()).decode()
    d = lambda pai, tag, **at: etree.SubElement(pai, f"{{{DS}}}{tag}", **at)  # noqa: E731
    sig = etree.SubElement(raiz, f"{{{DS}}}Signature", nsmap={None: DS})
    si = d(sig, "SignedInfo")
    d(si, "CanonicalizationMethod", Algorithm=C14N)
    d(si, "SignatureMethod", Algorithm="http://www.w3.org/2000/09/xmldsig#rsa-sha1")
    ref = d(si, "Reference", URI=f"#{alvo_id}")
    tr = d(ref, "Transforms")
    d(tr, "Transform", Algorithm="http://www.w3.org/2000/09/xmldsig#enveloped-signature")
    d(tr, "Transform", Algorithm=C14N)
    d(ref, "DigestMethod", Algorithm="http://www.w3.org/2000/09/xmldsig#sha1")
    d(ref, "DigestValue").text = digest
    d(sig, "SignatureValue").text = base64.b64encode(chave.sign(_c14n(si), padding.PKCS1v15(), hashes.SHA1())).decode()
    d(d(d(sig, "KeyInfo"), "X509Data"), "X509Certificate").text = base64.b64encode(
        crt.public_bytes(serialization.Encoding.DER)).decode()
    return raiz


# ------------------------------------------------------------------ SOAP
def _soap(servico: str, amb: str, corpo: etree._Element, timeout=60) -> etree._Element:
    """Envia o XML ao serviço da SEFAZ-SP e devolve o elemento de resposta (retEnviNFe, retConsSitNFe…)."""
    from . import icpbrasil
    arq, wsdl, acao = SERVICOS[servico]
    msg = corpo if isinstance(corpo, str) else etree.tostring(corpo, encoding="unicode")
    env = ('<?xml version="1.0" encoding="utf-8"?><soap12:Envelope xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance" '
           'xmlns:xsd="http://www.w3.org/2001/XMLSchema" xmlns:soap12="http://www.w3.org/2003/05/soap-envelope">'
           f'<soap12:Body><nfeDadosMsg xmlns="{WSDL}{wsdl}">{msg}</nfeDadosMsg></soap12:Body></soap12:Envelope>')

    def chamar():
        req = urllib.request.Request(HOST[amb] + arq, data=env.encode("utf-8"), method="POST", headers={
            "Content-Type": f'application/soap+xml; charset=utf-8; action="{WSDL}{wsdl}/{acao}"'})
        with urllib.request.urlopen(req, timeout=timeout, context=icpbrasil.contexto()) as r:
            return r.read()

    try:
        try:
            resp = chamar()
        except urllib.error.URLError as e:
            if "CERTIFICATE_VERIFY_FAILED" not in str(e):
                raise
            # cadeia incompleta: completa pelo AIA do certificado ou baixa as ACs oficiais do ITI e tenta de novo
            if not icpbrasil.corrigir_verificacao(HOST[amb] + arq):
                raise ErroNfe("Não consegui confirmar o certificado de segurança da SEFAZ (cadeia incompleta). "
                              "Coloque os certificados das ACs em certificados/icp-brasil (veja docs/NFE.md).")
            resp = chamar()
    except urllib.error.HTTPError as e:
        raise ErroNfe(f"SEFAZ respondeu HTTP {e.code}: {e.read()[:300].decode('utf-8', 'replace')}")
    except (urllib.error.URLError, OSError, ssl.SSLError, ValueError) as e:
        dica = (" A cadeia ICP-Brasil não resolveu: confira se o servidor tem acesso a acraiz.icpbrasil.gov.br ou "
                "coloque os certificados das ACs em certificados/icp-brasil.") if "CERTIFICATE_VERIFY_FAILED" in str(e) else ""
        raise ErroNfe(f"Sem conexão com a SEFAZ: {e}.{dica}")
    return extrair_resposta(resp)


def extrair_resposta(resp: bytes) -> etree._Element:
    r = etree.fromstring(resp)
    res = r.find(".//{*}nfeResultMsg")
    if res is None or not len(res):
        raise ErroNfe("Resposta da SEFAZ sem conteúdo.")
    return res[0]


def _t(el, tag):
    x = el.find(f".//{{{NS}}}{tag}")
    return (x.text or "").strip() if x is not None else ""


# ------------------------------------------------------------------ operações
def status_servico(amb=None) -> tuple[str, str]:
    amb = amb or ambiente()
    c = etree.Element(f"{{{NS}}}consStatServ", nsmap={None: NS}, versao="4.00")
    _sub(c, "tpAmb", "1" if amb == "producao" else "2")
    _sub(c, "cUF", "35")
    _sub(c, "xServ", "STATUS")
    r = _soap("status", amb, c, timeout=30)
    return _t(r, "cStat"), _t(r, "xMotivo")


def _com_ns(el) -> str:
    """Serializa o elemento sozinho (com o xmlns declarado nele)."""
    return etree.tostring(etree.fromstring(etree.tostring(el)), encoding="unicode")


def _aplicar_protocolo(n, nfe_assinada: etree._Element, prot: etree._Element):
    cstat = _t(prot, "cStat")
    if cstat in ("100", "150"):
        # montado como texto: a NFe e o protNFe mantêm o xmlns próprio (exigência do leiaute)
        n.xml_proc = ('<?xml version="1.0" encoding="UTF-8"?>'
                      f'<nfeProc xmlns="{NS}" versao="4.00">{_com_ns(nfe_assinada)}{_com_ns(prot)}</nfeProc>')
        n.protocolo = _t(prot, "nProt")
        n.status, n.erro = "autorizada", None
        n.autorizada_em = datetime.now(timezone.utc).replace(tzinfo=None)
    elif cstat in ("110", "301", "302", "303"):
        n.status, n.erro = "denegada", f"{cstat}: {_t(prot, 'xMotivo')}"
        n.protocolo = _t(prot, "nProt")
    else:
        n.status, n.erro = "rejeitada", f"{cstat}: {_t(prot, 'xMotivo')} (Nexus v{config.VERSAO})"


def conferir_assinatura(texto: str):
    """Relê o XML exatamente como vai ser enviado e confere digest e assinatura (como a SEFAZ faz)."""
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import padding
    from cryptography import x509
    raiz = etree.fromstring(texto.encode("utf-8"))
    sig = raiz.find(f"{{{DS}}}Signature")
    alvo_id = sig.find(f".//{{{DS}}}Reference").get("URI")[1:]
    alvo = next(e for e in raiz.iter() if e.get("Id") == alvo_id)
    if base64.b64encode(hashlib.sha1(_c14n(alvo)).digest()).decode() != sig.find(f".//{{{DS}}}DigestValue").text:
        raise ErroNfe("Conferência interna: o digest da assinatura não bate com o XML. Nada foi enviado.")
    crt = x509.load_der_x509_certificate(base64.b64decode(sig.find(f".//{{{DS}}}X509Certificate").text))
    try:
        crt.public_key().verify(base64.b64decode(sig.find(f"{{{DS}}}SignatureValue").text),
                                _c14n(sig.find(f"{{{DS}}}SignedInfo")), padding.PKCS1v15(), hashes.SHA1())
    except Exception:  # noqa: BLE001
        raise ErroNfe("Conferência interna: a assinatura não confere com o certificado A1 (a chave privada não é a "
                      "do certificado?). Nada foi enviado.")


def transmitir(n):
    nfe = assinar(montar_nfe(n), f"NFe{n.chave}")
    n.xml = etree.tostring(nfe, encoding="unicode")
    conferir_assinatura(n.xml)
    conferir_schema(n.xml)
    # enviNFe como texto: a NFe vai exatamente como foi assinada, com o próprio xmlns (senão a SEFAZ calcula a
    # assinatura sobre outro texto e recusa com 297 "Assinatura difere do calculado")
    env = (f'<enviNFe xmlns="{NS}" versao="4.00"><idLote>{str(n.id or n.numero)[-15:]}</idLote>'
           f'<indSinc>1</indSinc>{n.xml}</enviNFe>')
    n.status, n.erro = "processando", None
    try:
        r = _soap("autorizacao", n.ambiente, env)
    except ErroNfe as e:
        n.erro = f"{e} — use “Consultar” antes de reenviar."
        return n
    cstat = _t(r, "cStat")
    prot = r.find(f".//{{{NS}}}protNFe")
    if cstat == "104" and prot is not None:
        _aplicar_protocolo(n, etree.fromstring(n.xml), prot)
    elif cstat == "103":
        n.recibo = _t(r, "nRec")
        n.erro = "Lote recebido; aguardando processamento. Clique em “Consultar”."
    else:
        n.status, n.erro = "rejeitada", f"{cstat}: {_t(r, 'xMotivo')} (Nexus v{config.VERSAO})"
    return n


def consultar(n):
    c = etree.Element(f"{{{NS}}}consSitNFe", nsmap={None: NS}, versao="4.00")
    _sub(c, "tpAmb", "1" if n.ambiente == "producao" else "2")
    _sub(c, "xServ", "CONSULTAR")
    _sub(c, "chNFe", n.chave)
    r = _soap("consulta", n.ambiente, c)
    cstat = _t(r, "cStat")
    prot = r.find(f".//{{{NS}}}protNFe")
    if cstat in ("100", "150") and prot is not None and n.status != "autorizada" and n.xml:
        _aplicar_protocolo(n, etree.fromstring(n.xml), prot)
    elif cstat in ("101", "151", "155"):
        n.status = "cancelada"
    elif cstat == "217" and n.status == "processando":
        n.status, n.erro = "rejeitada", "A SEFAZ não recebeu esta NF-e (217). Pode reenviar."
    return cstat, _t(r, "xMotivo")


def _evento(n, tipo: str, seq: int, descricao: str, campos: list[tuple[str, str]]):
    """Envia um evento da NF-e (cancelamento, carta de correção) e devolve o retEvento aceito."""
    agora = datetime.now(FUSO) - timedelta(minutes=1)
    ident = f"ID{tipo}{n.chave}{seq:02d}"
    ev = etree.Element(f"{{{NS}}}evento", nsmap={None: NS}, versao="1.00")
    inf = _sub(ev, "infEvento", Id=ident)
    _sub(inf, "cOrgao", "35")
    _sub(inf, "tpAmb", "1" if n.ambiente == "producao" else "2")
    _sub(inf, "CNPJ", _dig(config.EMPRESA_CNPJ))
    _sub(inf, "chNFe", n.chave)
    _sub(inf, "dhEvento", agora.replace(microsecond=0).isoformat())
    _sub(inf, "tpEvento", tipo)
    _sub(inf, "nSeqEvento", str(seq))
    _sub(inf, "verEvento", "1.00")
    det = _sub(inf, "detEvento", versao="1.00")
    _sub(det, "descEvento", descricao)
    for tag, valor in campos:
        _sub(det, tag, valor)
    ev = assinar(ev, ident)
    texto = etree.tostring(ev, encoding="unicode")
    conferir_assinatura(texto)
    env = f'<envEvento xmlns="{NS}" versao="1.00"><idLote>{n.id or 1}</idLote>{texto}</envEvento>'
    r = _soap("evento", n.ambiente, env)
    ret = r.find(f".//{{{NS}}}retEvento")
    cstat = _t(ret, "cStat") if ret is not None else ""
    if cstat not in ("135", "136", "155"):
        raise ErroNfe(f"{cstat or _t(r, 'cStat')}: {(_t(ret, 'xMotivo') if ret is not None else '') or _t(r, 'xMotivo')}")
    return ret, texto


def cancelar(n, justificativa: str):
    just = _limpo(justificativa, 255)
    if n.status != "autorizada" or not n.protocolo:
        raise ErroNfe("Só dá para cancelar NF-e autorizada.")
    if len(just) < MOTIVO_CANCELAMENTO_MIN:
        raise ErroNfe("Explique o motivo com pelo menos 15 caracteres.")
    ret, _ = _evento(n, "110111", 1, "Cancelamento", [("nProt", n.protocolo), ("xJust", just)])
    n.status = "cancelada"
    n.cancelada_em = datetime.now(timezone.utc).replace(tzinfo=None)
    n.motivo_cancelamento = just
    n.xml_cancelamento = etree.tostring(ret, encoding="unicode")
    return n


def carta_correcao(n, texto: str) -> dict:
    """Carta de Correção Eletrônica (evento 110110). A última carta substitui as anteriores: escreva tudo nela."""
    txt = _limpo(texto, 1000)
    if n.status != "autorizada" or not n.protocolo:
        raise ErroNfe("Só NF-e autorizada aceita carta de correção.")
    if len(txt) < 15:
        raise ErroNfe("Descreva a correção com pelo menos 15 caracteres.")
    cartas = list(n.eventos or [])
    seq = max([c.get("seq", 0) for c in cartas] or [0]) + 1
    if seq > CCE_MAX:
        raise ErroNfe("Esta NF-e já tem 20 cartas de correção (limite da SEFAZ).")
    ret, ev_xml = _evento(n, "110110", seq, "Carta de Correcao", [("xCorrecao", txt), ("xCondUso", COND_USO_CCE)])
    carta = {"seq": seq, "texto": txt, "protocolo": _t(ret, "nProt"),
             "em": datetime.now(timezone.utc).replace(tzinfo=None).isoformat(timespec="seconds"),
             "xml": (f'<procEventoNFe xmlns="{NS}" versao="1.00">{ev_xml}{_com_ns(ret)}</procEventoNFe>')}
    n.eventos = cartas + [carta]
    return carta


def inutilizar(amb: str, serie: int, ini: int, fim: int, justificativa: str) -> tuple[str, str]:
    """Inutiliza a faixa de números (pulados, nunca autorizados). Devolve (protocolo, XML de retorno)."""
    just = _limpo(justificativa, 255)
    if amb not in ("homologacao", "producao"):
        raise ErroNfe("A emissão de NF-e está desligada.")
    if not (1 <= ini <= fim <= 999999999):
        raise ErroNfe("Confira os números: o inicial não pode ser maior que o final.")
    if fim - ini > 999:
        raise ErroNfe("Inutilize no máximo 1000 números por vez.")
    if len(just) < 15:
        raise ErroNfe("Explique o motivo com pelo menos 15 caracteres.")
    cnpj = _dig(config.EMPRESA_CNPJ)
    ano = datetime.now(FUSO).strftime("%y")
    ident = f"ID35{ano}{cnpj}55{int(serie):03d}{ini:09d}{fim:09d}"
    raiz = etree.Element(f"{{{NS}}}inutNFe", nsmap={None: NS}, versao="4.00")
    inf = _sub(raiz, "infInut", Id=ident)
    _sub(inf, "tpAmb", "1" if amb == "producao" else "2")
    _sub(inf, "xServ", "INUTILIZAR")
    _sub(inf, "cUF", "35")
    _sub(inf, "ano", ano)
    _sub(inf, "CNPJ", cnpj)
    _sub(inf, "mod", "55")
    _sub(inf, "serie", int(serie))
    _sub(inf, "nNFIni", ini)
    _sub(inf, "nNFFin", fim)
    _sub(inf, "xJust", just)
    texto = etree.tostring(assinar(raiz, ident), encoding="unicode")
    conferir_assinatura(texto)
    r = _soap("inutilizacao", amb, texto)
    cstat = _t(r, "cStat")
    if cstat != "102":
        raise ErroNfe(f"{cstat}: {_t(r, 'xMotivo')}")
    return _t(r, "nProt"), etree.tostring(r, encoding="unicode")
