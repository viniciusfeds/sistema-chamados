"""Compras: solicitação de material pelo técnico, aprovação, cotação com fornecedores, compra com nota fiscal,
recebimento e destino do material (estoque, chamado ou uso interno)."""
import logging
import re
import secrets
from datetime import date, datetime, timezone

from lxml import etree
from sqlalchemy import func, select

from . import config, estoque
from .models import (Compra, ContaPagar, Cotacao, CotacaoFornecedor, Fornecedor, ItemCatalogo, ItemCompra,
                     ItemCotacao, ItemSolicitacao, SolicitacaoCompra)

log = logging.getLogger("chamados.compras")
NS = "http://www.portalfiscal.inf.br/nfe"


class ErroCompra(Exception):
    pass


def _agora():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _dig(t):
    return re.sub(r"\D", "", t or "")


def proximo(db, modelo) -> int:
    return (db.scalar(select(func.max(modelo.numero))) or 0) + 1


# ------------------------------------------------------------------ itens digitados nos formulários
def itens_do_form(descricoes, quantidades, unidades, valores, catalogos=None, tipos=None, codigos=None, ncms=None):
    """Junta as listas do formulário em itens válidos. Valores em reais (texto) -> centavos."""
    from .financeiro import centavos, numero
    out = []
    for k, desc in enumerate(descricoes or []):
        desc = (desc or "").strip()
        if not desc:
            continue
        try:
            qtd = numero((quantidades or [])[k] if k < len(quantidades or []) else "1", 1) or 1
        except (ValueError, TypeError):
            raise ErroCompra(f"Quantidade inválida no item “{desc}”.")
        if qtd <= 0:
            raise ErroCompra(f"Quantidade inválida no item “{desc}”.")
        v = (valores or [])[k] if k < len(valores or []) else ""
        try:
            val = centavos(v) if str(v).strip() else None
        except (ValueError, TypeError):
            raise ErroCompra(f"Valor inválido no item “{desc}”.")
        cat = (catalogos or [])[k] if k < len(catalogos or []) else ""
        out.append({"descricao": desc[:250], "quantidade": round(qtd, 4),
                    "unidade": ((unidades or [])[k] if k < len(unidades or []) else "UN").strip().upper()[:6] or "UN",
                    "valor": val, "catalogo_id": int(cat) if str(cat).isdigit() else None,
                    "tipo": ((tipos or [])[k] if k < len(tipos or []) else "material") or "material",
                    "codigo": ((codigos or [])[k] if k < len(codigos or []) else "").strip()[:60] or None,
                    "ncm": _dig((ncms or [])[k] if k < len(ncms or []) else "")[:8] or None})
    if not out:
        raise ErroCompra("Informe pelo menos um item.")
    return out


# ------------------------------------------------------------------ solicitação
def precisa_aprovacao(sol) -> bool:
    limite = round((config.COMPRAS_LIMITE_APROVACAO or 0) * 100)
    if limite <= 0:
        return True
    if any(i.valor_estimado is None for i in sol.itens):
        return True
    return sol.total_estimado > limite


def solicitar(db, u, itens, motivo, destino="estoque", chamado=None, urgente=False, precisa_ate=None):
    if not (motivo or "").strip():
        raise ErroCompra("Conte o motivo: para que é o material.")
    s = SolicitacaoCompra(numero=proximo(db, SolicitacaoCompra), solicitante_id=u.id, motivo=motivo.strip()[:2000],
                          destino=destino if destino in ("estoque", "chamado", "interno") else "estoque",
                          chamado_id=chamado.id if chamado else None, urgente=bool(urgente), precisa_ate=precisa_ate,
                          status="solicitada")
    if s.destino == "chamado" and not chamado:
        raise ErroCompra("Informe o chamado onde o material vai ser usado.")
    for k, it in enumerate(itens):
        s.itens.append(ItemSolicitacao(ordem=k, descricao=it["descricao"], quantidade=it["quantidade"],
                                       unidade=it["unidade"], valor_estimado=it["valor"], catalogo_id=it["catalogo_id"],
                                       tipo="ferramenta" if it["tipo"] == "ferramenta" else "material"))
    db.add(s)
    db.flush()
    if not precisa_aprovacao(s):
        s.status, s.aprovado_em, s.resposta = "aprovada", _agora(), "Aprovada automaticamente (dentro do limite)."
    db.commit()
    return s


def aprovar(db, s, u, aprovado: bool, resposta=""):
    if s.status != "solicitada":
        raise ErroCompra("Esta solicitação não está aguardando aprovação.")
    if not aprovado and not (resposta or "").strip():
        raise ErroCompra("Informe o motivo da recusa.")
    s.status = "aprovada" if aprovado else "recusada"
    s.aprovado_por_id, s.aprovado_em, s.resposta = u.id, _agora(), (resposta or "").strip()[:300] or None
    db.commit()
    return s


# ------------------------------------------------------------------ fornecedores
def achar_ou_criar_fornecedor(db, dados: dict) -> Fornecedor:
    doc = _dig(dados.get("cnpj") or dados.get("documento"))
    f = db.scalar(select(Fornecedor).where(Fornecedor.documento == doc)) if doc else None
    if f:
        return f
    f = Fornecedor(nome=(dados.get("nome") or "Fornecedor")[:160], nome_fantasia=(dados.get("fantasia") or None),
                   documento=doc or None, ie=dados.get("ie") or None, telefone=dados.get("fone") or None,
                   email=dados.get("email") or None, cep=_dig(dados.get("cep"))[:8] or None,
                   logradouro=dados.get("logradouro") or None, numero=dados.get("numero") or None,
                   bairro=dados.get("bairro") or None, municipio=dados.get("municipio") or None,
                   uf=(dados.get("uf") or None), ativo=True)
    db.add(f)
    db.flush()
    return f


# ------------------------------------------------------------------ cotação
def criar_cotacao(db, u, titulo, itens, fornecedores, prazo=None, observacao="", solicitacao=None):
    if not fornecedores:
        raise ErroCompra("Escolha pelo menos um fornecedor.")
    c = Cotacao(numero=proximo(db, Cotacao), titulo=(titulo or "Cotação").strip()[:160], prazo=prazo,
                observacao=(observacao or "").strip() or None, autor_id=u.id,
                solicitacao_id=solicitacao.id if solicitacao else None)
    for k, it in enumerate(itens):
        c.itens.append(ItemCotacao(ordem=k, descricao=it["descricao"], quantidade=it["quantidade"], unidade=it["unidade"],
                                   catalogo_id=it.get("catalogo_id")))
    for f in fornecedores:
        c.fornecedores.append(CotacaoFornecedor(fornecedor_id=f.id, fornecedor=f, token=secrets.token_urlsafe(24)))
    db.add(c)
    if solicitacao and solicitacao.status == "aprovada":
        solicitacao.status = "cotacao"
    db.commit()
    return c


def link_cotacao(cf, base: str) -> str:
    return f"{base}/cotacao/{cf.token}"


def enviar_cotacao(db, c, base: str, so_pendentes=True) -> tuple[int, list]:
    """E-mail com o link para cada fornecedor. Devolve (enviados, problemas)."""
    from .rotas_financeiro import enviar_email
    enviados, problemas = 0, []
    for cf in c.fornecedores:
        if so_pendentes and (cf.enviado_em or cf.respondido_em):
            continue
        f = cf.fornecedor
        if not (f.email or "").strip():
            cf.erro_envio = "Fornecedor sem e-mail: envie o link por WhatsApp ou lance os preços aqui."
            problemas.append(f"{f.exibicao}: sem e-mail")
            continue
        if not config.SMTP_HOST:
            cf.erro_envio = "E-mail (SMTP) não configurado: envie o link manualmente."
            problemas.append(f"{f.exibicao}: e-mail não configurado")
            continue
        linhas = "\n".join(f"- {('%g' % i.quantidade).replace('.', ',')} {i.unidade} — {i.descricao}" for i in c.itens)
        prazo = f"\nPrazo para responder: {c.prazo:%d/%m/%Y}." if c.prazo else ""
        texto = (f"Olá{', ' + f.contato if f.contato else ''},\n\n{config.EMPRESA_RAZAO or config.EMPRESA_NOME} pede "
                 f"cotação dos itens abaixo ({c.numero_fmt} — {c.titulo}):\n\n{linhas}\n{prazo}\n\n"
                 f"Informe os preços, o frete e o prazo de entrega por este link (não precisa de senha):\n"
                 f"{link_cotacao(cf, base)}\n\n" + (f"Observações: {c.observacao}\n\n" if c.observacao else "")
                 + f"Obrigado!\n{config.EMPRESA_NOME}\n")
        try:
            enviar_email(f.email.strip(), f"Pedido de cotação {c.numero_fmt} — {config.EMPRESA_NOME}", texto)
            cf.enviado_em, cf.erro_envio = _agora(), None
            enviados += 1
        except Exception as e:  # noqa: BLE001
            cf.erro_envio = f"Não enviado: {e}"[:300]
            problemas.append(f"{f.exibicao}: {e}")
    db.commit()
    return enviados, problemas


def responder(db, cf, precos: dict, frete=None, prazo_dias=None, condicoes="", observacao="", respondente="",
              lancado_por=None):
    if cf.cotacao.status != "aberta":
        raise ErroCompra("Esta cotação já foi encerrada.")
    ok = {str(it.id): v for it in cf.cotacao.itens if (v := precos.get(str(it.id))) is not None and v >= 0}
    if not ok:
        raise ErroCompra("Informe o preço de pelo menos um item.")
    cf.precos, cf.frete = ok, frete if frete and frete > 0 else 0
    cf.prazo_entrega_dias = prazo_dias if prazo_dias and prazo_dias >= 0 else None
    cf.condicoes = (condicoes or "").strip()[:200] or None
    cf.observacao = (observacao or "").strip()[:2000] or None
    cf.respondente = (respondente or "").strip()[:120] or None
    cf.respondido_em = _agora()
    cf.lancado_por_id = lancado_por.id if lancado_por else None
    db.commit()
    return cf


def comparar(c) -> dict:
    """Menor preço de cada item e o total de cada fornecedor (o melhor total completo vem marcado)."""
    respostas = [cf for cf in c.fornecedores if cf.respondido_em]
    menor = {}
    for it in c.itens:
        vals = [cf.preco(it.id) for cf in respostas if cf.preco(it.id) is not None]
        menor[it.id] = min(vals) if vals else None
    completos = [cf for cf in respostas if cf.completo(c.itens)]
    melhor = min(completos, key=lambda cf: cf.total(c.itens)) if completos else None
    return {"respostas": respostas, "menor": menor, "melhor": melhor}


def escolher(db, u, c, cf, justificativa="", hoje=None):
    """Fecha a cotação com o fornecedor escolhido e gera a compra com os preços dele."""
    if c.status != "aberta":
        raise ErroCompra("Esta cotação já foi encerrada.")
    if not cf.respondido_em or cf.cotacao_id != c.id:
        raise ErroCompra("Esse fornecedor ainda não respondeu.")
    faltam = [it.descricao for it in c.itens if cf.preco(it.id) is None]
    comp = comparar(c)
    if comp["melhor"] and comp["melhor"].id != cf.id and not (justificativa or "").strip():
        raise ErroCompra("Esse não é o menor total: conte por que escolheu (prazo, qualidade, confiança…).")
    sol = c.solicitacao
    p = Compra(numero=proximo(db, Compra), fornecedor_id=cf.fornecedor_id, cotacao_id=c.id,
               solicitacao_id=sol.id if sol else None, data=hoje or date.today(), status="comprada",
               destino=sol.destino if sol else "estoque", chamado_id=sol.chamado_id if sol else None,
               frete=cf.frete or 0, autor_id=u.id,
               observacao=(f"Cotação {c.numero_fmt}." + (f" Itens sem preço deste fornecedor: {', '.join(faltam)}." if faltam else "")
                           + (f" Prazo de entrega: {cf.prazo_entrega_dias} dia(s)." if cf.prazo_entrega_dias is not None else "")
                           + (f" Condições: {cf.condicoes}." if cf.condicoes else "")))
    for k, it in enumerate(c.itens):
        if cf.preco(it.id) is None:
            continue
        p.itens.append(ItemCompra(ordem=k, descricao=it.descricao, quantidade=it.quantidade, unidade=it.unidade,
                                  valor_unitario=cf.preco(it.id), catalogo_id=it.catalogo_id))
    db.add(p)
    db.flush()
    c.status, c.escolhido_id, c.compra_id = "encerrada", cf.id, p.id
    c.justificativa = (justificativa or "").strip()[:300] or None
    if sol and sol.status in ("aprovada", "cotacao"):
        sol.status = "comprada"
    db.commit()
    return p


# ------------------------------------------------------------------ nota fiscal (XML)
def ler_nfe(dados: bytes) -> dict:
    """Lê o XML de uma NF-e (nfeProc ou NFe) de compra: emitente, itens, totais e duplicatas."""
    try:
        parser = etree.XMLParser(resolve_entities=False, no_network=True, huge_tree=False, remove_comments=True)
        raiz = etree.fromstring(dados, parser)
    except etree.XMLSyntaxError:
        raise ErroCompra("Arquivo XML inválido.")
    inf = raiz.find(f".//{{{NS}}}infNFe")
    if inf is None:
        raise ErroCompra("Esse XML não é de uma NF-e (modelo 55).")

    def t(el, caminho):
        if el is None:
            return ""
        x = el.find("/".join(f"{{{NS}}}{p}" for p in caminho.split("/")))
        return (x.text or "").strip() if x is not None and x.text else ""

    def num(v):
        try:
            return float(v)
        except (TypeError, ValueError):
            return 0.0

    emit, ide, tot = inf.find(f"{{{NS}}}emit"), inf.find(f"{{{NS}}}ide"), inf.find(f".//{{{NS}}}ICMSTot")
    end = emit.find(f"{{{NS}}}enderEmit") if emit is not None else None
    itens = []
    for det in inf.findall(f"{{{NS}}}det"):
        prod = det.find(f"{{{NS}}}prod")
        q = num(t(prod, "qCom")) or 1
        vprod = num(t(prod, "vProd"))
        vdesc = num(t(prod, "vDesc"))
        itens.append({"codigo": t(prod, "cProd")[:60], "descricao": t(prod, "xProd")[:250], "ncm": t(prod, "NCM")[:8],
                      "unidade": (t(prod, "uCom") or "UN").upper()[:6], "quantidade": round(q, 4),
                      "valor": round((vprod - vdesc) * 100 / q), "total": round((vprod - vdesc) * 100)})
    dups = []
    for d in inf.findall(f"{{{NS}}}cobr/{{{NS}}}dup"):
        try:
            venc = date.fromisoformat(t(d, "dVenc"))
        except ValueError:
            continue
        dups.append({"numero": t(d, "nDup"), "vencimento": venc, "valor": round(num(t(d, "vDup")) * 100)})
    dh = t(ide, "dhEmi") or t(ide, "dEmi")
    try:
        emissao = date.fromisoformat(dh[:10])
    except ValueError:
        emissao = None
    dest_doc = _dig(t(inf.find(f"{{{NS}}}dest"), "CNPJ") or t(inf.find(f"{{{NS}}}dest"), "CPF"))
    return {"chave": (inf.get("Id") or "")[3:47], "numero": t(ide, "nNF"), "serie": t(ide, "serie"), "emissao": emissao,
            "emitente": {"cnpj": t(emit, "CNPJ") or t(emit, "CPF"), "nome": t(emit, "xNome"), "fantasia": t(emit, "xFant"),
                         "ie": t(emit, "IE"), "fone": t(end, "fone"), "cep": t(end, "CEP"), "logradouro": t(end, "xLgr"),
                         "numero": t(end, "nro"), "bairro": t(end, "xBairro"), "municipio": t(end, "xMun"), "uf": t(end, "UF")},
            "itens": itens, "frete": round(num(t(tot, "vFrete")) * 100), "desconto": 0,
            "total": round(num(t(tot, "vNF")) * 100), "duplicatas": dups,
            "para_outra_empresa": bool(dest_doc and _dig(config.EMPRESA_CNPJ) and dest_doc != _dig(config.EMPRESA_CNPJ))}


def sugerir_catalogo(db, fornecedor_id, codigo, descricao):
    """Já comprou esse código desse fornecedor? Usa o mesmo produto do catálogo. Senão, procura pela descrição."""
    if fornecedor_id and codigo:
        ic = db.scalar(select(ItemCompra).join(Compra).where(Compra.fornecedor_id == fornecedor_id,
                                                             ItemCompra.codigo_fornecedor == codigo,
                                                             ItemCompra.catalogo_id.is_not(None))
                       .order_by(ItemCompra.id.desc()))
        if ic:
            return ic.catalogo_id
    it = db.scalar(select(ItemCatalogo).where(ItemCatalogo.tipo == "produto",
                                              func.lower(ItemCatalogo.descricao) == (descricao or "").strip().lower()))
    return it.id if it else None


# ------------------------------------------------------------------ compra
def registrar(db, u, fornecedor, itens, data, *, destino="estoque", chamado=None, frete=0, desconto=0, nf=None,
              nf_arquivo=None, observacao="", solicitacao=None, pagamento="nao", forma="pix", vencimento=None):
    """Registra a compra. nf: dict lido do XML (opcional). pagamento: 'pago' | 'a_pagar' | 'nao'."""
    if not fornecedor:
        raise ErroCompra("Escolha o fornecedor (ou cadastre um).")
    if destino == "chamado" and not chamado:
        raise ErroCompra("Informe o chamado que vai receber o material.")
    for it in itens:
        if it.get("valor") is None:
            raise ErroCompra(f"Informe o valor do item “{it['descricao']}”.")
    p = Compra(numero=proximo(db, Compra), fornecedor_id=fornecedor.id, data=data, status="comprada",
               destino=destino if destino in ("estoque", "chamado", "interno") else "estoque",
               chamado_id=chamado.id if chamado else None, frete=max(frete or 0, 0), desconto=max(desconto or 0, 0),
               nf_arquivo=nf_arquivo, observacao=(observacao or "").strip() or None, autor_id=u.id,
               solicitacao_id=solicitacao.id if solicitacao else None)
    if nf:
        p.nf_numero, p.nf_chave, p.nf_data = nf.get("numero") or None, nf.get("chave") or None, nf.get("emissao")
        p.nf_xml = nf.get("_xml")
    for k, it in enumerate(itens):
        cat = it.get("catalogo_id") or sugerir_catalogo(db, fornecedor.id, it.get("codigo"), it["descricao"])
        p.itens.append(ItemCompra(ordem=k, descricao=it["descricao"], quantidade=it["quantidade"], unidade=it["unidade"],
                                  valor_unitario=it["valor"], catalogo_id=cat, codigo_fornecedor=it.get("codigo"),
                                  ncm=it.get("ncm")))
    db.add(p)
    db.flush()
    if solicitacao and solicitacao.status in ("aprovada", "cotacao", "solicitada"):
        solicitacao.status = "comprada"
    lancar_pagamento(db, u, p, pagamento, forma=forma, vencimento=vencimento,
                     duplicatas=(nf or {}).get("duplicatas") if pagamento == "a_pagar" and not vencimento else None)
    db.commit()
    return p


def contas_da_compra(db, p):
    return db.scalars(select(ContaPagar).where(ContaPagar.compra_id == p.id, ContaPagar.status != "cancelado")
                      .order_by(ContaPagar.vencimento)).all()


def lancar_pagamento(db, u, p, modo, *, forma="pix", vencimento=None, duplicatas=None, hoje=None):
    """Lança a compra no contas a pagar: já paga, a pagar (vencimento ou duplicatas da nota) ou não lança."""
    if modo not in ("pago", "a_pagar") or contas_da_compra(db, p):
        return []
    f = p.fornecedor
    base = f"Compra {p.numero_fmt}" + (f" — NF {p.nf_numero}" if p.nf_numero else "")
    contas = []
    if modo == "pago":
        dia = hoje or p.data
        contas.append(ContaPagar(descricao=base, fornecedor=f.exibicao if f else None, fornecedor_id=f.id if f else None,
                                 categoria="Material e equipamentos", valor=p.total, vencimento=dia, status="pago",
                                 pago_em=dia, valor_pago=p.total, forma=forma, compra_id=p.id, autor_id=u.id))
    elif duplicatas:
        n = len(duplicatas)
        for k, d in enumerate(duplicatas, 1):
            contas.append(ContaPagar(descricao=f"{base} — parcela {k}/{n}" if n > 1 else base,
                                     fornecedor=f.exibicao if f else None, fornecedor_id=f.id if f else None,
                                     categoria="Material e equipamentos", valor=d["valor"], vencimento=d["vencimento"],
                                     compra_id=p.id, autor_id=u.id, parcela=k, total_parcelas=n))
    else:
        if not vencimento:
            raise ErroCompra("Informe o vencimento do pagamento.")
        contas.append(ContaPagar(descricao=base, fornecedor=f.exibicao if f else None, fornecedor_id=f.id if f else None,
                                 categoria="Material e equipamentos", valor=p.total, vencimento=vencimento,
                                 compra_id=p.id, autor_id=u.id))
    for c in contas:
        db.add(c)
    return contas


def _produto_do_item(db, it, margem=None):
    """Produto do catálogo para o item (cria se não houver), para dar entrada no estoque."""
    if it.catalogo_id and it.item:
        return it.item
    m = config.ORC_MARGEM_PADRAO_PCT if margem is None else margem
    prod = ItemCatalogo(tipo="produto", descricao=it.descricao[:250], unidade=it.unidade or "UN", ncm=it.ncm,
                        custo=it.valor_unitario, margem=m, preco=round(it.valor_unitario * (1 + m / 100)), estoque=0,
                        ativo=True)
    db.add(prod)
    db.flush()
    it.catalogo_id, it.item = prod.id, prod
    return prod


def receber(db, u, p, recebidas: dict, quando, observacao=""):
    """Confere a entrega. recebidas: {item_id: quantidade que chegou agora}. Dá entrada no estoque e, se o destino é
    um chamado, já lança as peças nele."""
    if p.status in ("recebida", "cancelada"):
        raise ErroCompra("Esta compra não tem nada a receber.")
    houve = False
    for it in p.itens:
        q = recebidas.get(it.id) or 0
        falta = round(it.quantidade - (it.quantidade_recebida or 0), 4)
        if q <= 0:
            continue
        if q > falta + 1e-9:
            raise ErroCompra(f"“{it.descricao}”: chegou mais do que falta receber ({('%g' % falta).replace('.', ',')}).")
        it.quantidade_recebida = round((it.quantidade_recebida or 0) + q, 4)
        houve = True
        if p.destino in ("estoque", "chamado"):
            prod = _produto_do_item(db, it)
            estoque.entrada(db, prod, q, custo=it.valor_unitario, obs=f"Compra {p.numero_fmt}", autor_id=u.id)
            if p.destino == "chamado" and p.chamado:
                estoque.usar(db, prod, q, p.chamado, autor_id=u.id)
    if not houve:
        raise ErroCompra("Informe a quantidade que chegou de pelo menos um item.")
    p.status = "parcial" if p.pendentes else "recebida"
    p.recebido_em, p.recebido_por_id = quando, u.id
    if observacao.strip():
        p.observacao = ((p.observacao or "") + f"\nRecebimento {quando:%d/%m/%Y}: {observacao.strip()}").strip()
    if p.status == "recebida" and p.solicitacao and p.solicitacao.status == "comprada":
        p.solicitacao.status = "recebida"
    db.commit()
    return p


def cancelar(db, p):
    if any((i.quantidade_recebida or 0) > 0 for i in p.itens):
        raise ErroCompra("Já chegou material desta compra: não dá para cancelar.")
    for c in contas_da_compra(db, p):
        if c.status == "pago":
            raise ErroCompra("Esta compra já tem pagamento feito: estorne no contas a pagar antes.")
        c.status = "cancelado"
    p.status = "cancelada"
    from .models import NotaRecebida
    for nr in db.scalars(select(NotaRecebida).where(NotaRecebida.compra_id == p.id)).all():
        nr.compra_id, nr.status = None, "completa" if nr.xml else "resumo"
    if p.solicitacao and p.solicitacao.status == "comprada":
        p.solicitacao.status = "aprovada"
    db.commit()


# ------------------------------------------------------------------ histórico de preços
def historico_precos(db, texto="", catalogo_id=None, limite=200):
    st = (select(ItemCompra, Compra).join(Compra).where(Compra.status != "cancelada")
          .order_by(Compra.data.desc(), ItemCompra.id.desc()))
    if catalogo_id:
        st = st.where(ItemCompra.catalogo_id == catalogo_id)
    elif texto.strip():
        for palavra in texto.split()[:5]:
            st = st.where(ItemCompra.descricao.ilike(f"%{palavra}%"))
    linhas = db.execute(st.limit(limite)).all()
    por_forn = {}
    for it, c in linhas:
        nome = c.fornecedor.exibicao if c.fornecedor else "—"
        x = por_forn.setdefault(nome, {"fornecedor": nome, "vezes": 0, "menor": None, "ultimo": None, "ultima_data": None,
                                       "soma": 0, "qtd": 0})
        x["vezes"] += 1
        x["menor"] = it.valor_unitario if x["menor"] is None else min(x["menor"], it.valor_unitario)
        if x["ultima_data"] is None:
            x["ultimo"], x["ultima_data"] = it.valor_unitario, c.data
        x["soma"] += it.valor_unitario * it.quantidade
        x["qtd"] += it.quantidade
    resumo = sorted(({**x, "media": round(x["soma"] / x["qtd"]) if x["qtd"] else None} for x in por_forn.values()),
                    key=lambda x: x["menor"] or 0)
    return {"linhas": linhas, "resumo": resumo}
