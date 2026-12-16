"""Telas do módulo de compras."""
import secrets
from datetime import timedelta

from fastapi import Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, Response
from sqlalchemy import or_, select
from sqlalchemy.orm import Session, selectinload

from . import compras, config
from .auth import checar_csrf, limite_publico, so_admin, so_equipe
from .db import get_db
from .financeiro import brl, centavos, numero
from .main import _data, _int, agora, app, base_url, flash, render, tpl, voltar
from .models import (DESTINOS_COMPRA, STATUS_COMPRA, STATUS_SOLICITACAO, Chamado, Compra, Cotacao, CotacaoFornecedor,
                     Fornecedor, ItemCatalogo, SolicitacaoCompra, Usuario)
from .rotas_pagar import PASTA as PASTA_ARQ, _salvar_arquivo

tpl.env.globals.update(STATUS_SOLICITACAO=STATUS_SOLICITACAO, STATUS_COMPRA=STATUS_COMPRA,
                       DESTINOS_COMPRA=DESTINOS_COMPRA, compras_pendentes=lambda u=None: _pendentes(u))
PASTA_XML = config.DADOS_DIR / "compras" / "xml"


def _hoje():
    return agora().date()


def _pendentes(u=None) -> int:
    """Admin: solicitações a aprovar. Técnico: nada (o contador é do administrador)."""
    if not u or u.papel != "admin":
        return 0
    from .db import SessionLocal
    try:
        with SessionLocal() as db:
            return len(db.scalars(select(SolicitacaoCompra.id).where(SolicitacaoCompra.status == "solicitada")).all())
    except Exception:  # noqa: BLE001
        return 0


def _chamado(db, numero_ch, u):
    if not _int(numero_ch):
        return None
    ch = db.scalar(select(Chamado).where(Chamado.numero == _int(numero_ch)))
    if not ch:
        raise compras.ErroCompra(f"Chamado {numero_ch} não encontrado.")
    from .auth import pode_ver
    if not pode_ver(u, ch):
        raise compras.ErroCompra("Chamado não encontrado.")
    return ch


def _produtos(db):
    return db.scalars(select(ItemCatalogo).where(ItemCatalogo.ativo, ItemCatalogo.tipo == "produto")
                      .order_by(ItemCatalogo.descricao)).all()


def _fornecedores(db, so_ativos=True):
    st = select(Fornecedor).order_by(Fornecedor.nome)
    if so_ativos:
        st = st.where(Fornecedor.ativo)
    return db.scalars(st).all()


# ================================================================== painel
@app.get("/compras", response_class=HTMLResponse)
def compras_painel(request: Request, aba: str = "solicitacoes", status: str = "", u: Usuario = Depends(so_equipe),
                   db: Session = Depends(get_db)):
    admin = u.papel == "admin"
    aba = aba if aba in ("solicitacoes", "cotacoes", "compras") else "solicitacoes"
    if not admin:
        aba = "solicitacoes"
    sols = select(SolicitacaoCompra).order_by(SolicitacaoCompra.id.desc()).limit(200)
    if not admin:
        sols = sols.where(SolicitacaoCompra.solicitante_id == u.id)
    if status and aba == "solicitacoes":
        sols = sols.where(SolicitacaoCompra.status == status)
    ctx = {"aba": aba, "status": status, "admin": admin,
           "solicitacoes": db.scalars(sols.options(selectinload(SolicitacaoCompra.itens))).all() if aba == "solicitacoes" else []}
    if admin:
        ctx["n_aprovar"] = len(db.scalars(select(SolicitacaoCompra.id).where(SolicitacaoCompra.status == "solicitada")).all())
        ctx["n_aprovadas"] = len(db.scalars(select(SolicitacaoCompra.id).where(SolicitacaoCompra.status == "aprovada")).all())
        ctx["n_cotacoes"] = len(db.scalars(select(Cotacao.id).where(Cotacao.status == "aberta")).all())
        ctx["n_receber"] = len(db.scalars(select(Compra.id).where(Compra.status.in_(("comprada", "parcial")))).all())
        if aba == "cotacoes":
            ctx["cotacoes"] = db.scalars(select(Cotacao).order_by(Cotacao.id.desc()).limit(200)
                                         .options(selectinload(Cotacao.fornecedores), selectinload(Cotacao.itens))).all()
        if aba == "compras":
            st = select(Compra).order_by(Compra.id.desc()).limit(300).options(selectinload(Compra.itens))
            if status:
                st = st.where(Compra.status == status)
            ctx["lista_compras"] = db.scalars(st).all()
    return render(request, "compras.html", u=u, **ctx)


# ================================================================== solicitações
@app.get("/compras/solicitacoes/nova", response_class=HTMLResponse)
def solicitacao_nova(request: Request, chamado: str = "", u: Usuario = Depends(so_equipe), db: Session = Depends(get_db)):
    ch = None
    if _int(chamado):
        ch = db.scalar(select(Chamado).where(Chamado.numero == _int(chamado)))
    return render(request, "compras_solicitacao_nova.html", u=u, ch=ch, produtos=_produtos(db),
                  limite=config.COMPRAS_LIMITE_APROVACAO)


@app.post("/compras/solicitacoes", dependencies=[Depends(checar_csrf)])
def solicitacao_criar(request: Request, motivo: str = Form(""), destino: str = Form("estoque"), chamado: str = Form(""),
                      urgente: str = Form(""), precisa_ate: str = Form(""), descricao: list[str] = Form(default=[]),
                      quantidade: list[str] = Form(default=[]), unidade: list[str] = Form(default=[]),
                      valor: list[str] = Form(default=[]), catalogo: list[str] = Form(default=[]),
                      tipo: list[str] = Form(default=[]), u: Usuario = Depends(so_equipe), db: Session = Depends(get_db)):
    try:
        itens = compras.itens_do_form(descricao, quantidade, unidade, valor, catalogo, tipo)
        ch = _chamado(db, chamado, u)
        s = compras.solicitar(db, u, itens, motivo, destino, ch, bool(urgente), _data(precisa_ate))
    except compras.ErroCompra as e:
        flash(request, str(e), "erro")
        return voltar("/compras/solicitacoes/nova" + (f"?chamado={chamado}" if _int(chamado) else ""))
    if s.status == "solicitada":
        from . import avisos
        avisos.avisar_equipe(f"[Compras] {s.numero_fmt} aguardando aprovação — {u.nome}",
                             f"{u.nome} pediu material{' (URGENTE)' if s.urgente else ''}:\n\n"
                             + "\n".join(f"- {('%g' % i.quantidade).replace('.', ',')} {i.unidade} {i.descricao}" for i in s.itens)
                             + f"\n\nMotivo: {s.motivo}\n\n{config.URL_PUBLICA or ''}/compras/solicitacoes/{s.numero}\n")
        flash(request, f"Solicitação {s.numero_fmt} enviada. Aguarda a aprovação do administrador.")
    else:
        flash(request, f"Solicitação {s.numero_fmt} aprovada automaticamente (dentro do limite de {brl(round(config.COMPRAS_LIMITE_APROVACAO * 100))}).")
    return voltar(f"/compras/solicitacoes/{s.numero}")


def _sol(db, numero_sc, u) -> SolicitacaoCompra:
    s = db.scalar(select(SolicitacaoCompra).where(SolicitacaoCompra.numero == numero_sc))
    if not s or (u.papel != "admin" and s.solicitante_id != u.id):
        raise HTTPException(404, "Solicitação não encontrada.")
    return s


@app.get("/compras/solicitacoes/{numero_sc}", response_class=HTMLResponse)
def solicitacao_ver(request: Request, numero_sc: int, u: Usuario = Depends(so_equipe), db: Session = Depends(get_db)):
    s = _sol(db, numero_sc, u)
    cots = db.scalars(select(Cotacao).where(Cotacao.solicitacao_id == s.id)).all()
    comps = db.scalars(select(Compra).where(Compra.solicitacao_id == s.id)).all()
    return render(request, "compras_solicitacao.html", u=u, s=s, cotacoes=cots, compras_feitas=comps,
                  precisa=compras.precisa_aprovacao(s))


@app.post("/compras/solicitacoes/{numero_sc}/decidir", dependencies=[Depends(checar_csrf)])
def solicitacao_decidir(request: Request, numero_sc: int, decisao: str = Form(...), resposta: str = Form(""),
                        u: Usuario = Depends(so_admin), db: Session = Depends(get_db)):
    s = _sol(db, numero_sc, u)
    try:
        if decisao == "cancelar":
            if s.status in ("comprada", "recebida"):
                raise compras.ErroCompra("Já foi comprada: cancele a compra.")
            s.status = "cancelada"
            db.commit()
            flash(request, f"{s.numero_fmt} cancelada.")
        else:
            compras.aprovar(db, s, u, decisao == "aprovar", resposta)
            flash(request, f"{s.numero_fmt} {'aprovada' if s.status == 'aprovada' else 'recusada'}.")
    except compras.ErroCompra as e:
        flash(request, str(e), "erro")
    return voltar(f"/compras/solicitacoes/{numero_sc}")


# ================================================================== fornecedores
@app.get("/compras/fornecedores", response_class=HTMLResponse)
def fornecedores(request: Request, q: str = "", editar: str = "", novo: str = "", u: Usuario = Depends(so_admin),
                 db: Session = Depends(get_db)):
    st = select(Fornecedor).order_by(Fornecedor.ativo.desc(), Fornecedor.nome)
    if q.strip():
        t = f"%{q.strip()}%"
        st = st.where(or_(Fornecedor.nome.ilike(t), Fornecedor.nome_fantasia.ilike(t), Fornecedor.categorias.ilike(t),
                          Fornecedor.documento.ilike(f"%{compras._dig(q)}%") if compras._dig(q) else Fornecedor.nome.ilike(t)))
    ed = db.get(Fornecedor, _int(editar)) if _int(editar) else None
    return render(request, "compras_fornecedores.html", u=u, lista=db.scalars(st).all(), ed=ed, q=q,
                  abrir_form=bool(ed or novo))


@app.post("/compras/fornecedores/salvar", dependencies=[Depends(checar_csrf)])
async def fornecedor_salvar(request: Request, u: Usuario = Depends(so_admin), db: Session = Depends(get_db)):
    f = await request.form()
    g = lambda k: (f.get(k) or "").strip()
    fo = db.get(Fornecedor, _int(g("fid"))) if _int(g("fid")) else Fornecedor(ativo=True)
    if not g("nome"):
        flash(request, "Informe o nome do fornecedor.", "erro")
        return voltar("/compras/fornecedores?novo=1#form")
    doc = compras._dig(g("documento"))
    if doc and len(doc) not in (11, 14):
        flash(request, "CNPJ/CPF inválido.", "erro")
        return voltar("/compras/fornecedores?novo=1#form")
    outro = db.scalar(select(Fornecedor).where(Fornecedor.documento == doc, Fornecedor.id != (fo.id or 0))) if doc else None
    if outro:
        flash(request, f"Já existe o fornecedor {outro.nome} com esse CNPJ/CPF.", "erro")
        return voltar(f"/compras/fornecedores?editar={outro.id}#form")
    fo.nome, fo.nome_fantasia, fo.documento = g("nome")[:160], g("nome_fantasia")[:160] or None, doc or None
    for campo, n in (("ie", 20), ("contato", 120), ("email", 160), ("telefone", 30), ("logradouro", 160), ("numero", 20),
                     ("complemento", 80), ("bairro", 80), ("municipio", 80), ("categorias", 200), ("pix_chave", 100)):
        setattr(fo, campo, g(campo)[:n] or None)
    fo.cep, fo.uf = compras._dig(g("cep"))[:8] or None, g("uf").upper()[:2] or None
    fo.observacoes = g("observacoes") or None
    if fo.id:
        fo.ativo = bool(f.get("ativo"))
    db.add(fo)
    db.commit()
    flash(request, f"Fornecedor {fo.exibicao} salvo.")
    volta = g("voltar_para")
    from .seguranca import destino_interno
    return voltar(destino_interno(volta, "/compras/fornecedores") if volta else "/compras/fornecedores")


# ================================================================== cotações
@app.get("/compras/cotacoes/nova", response_class=HTMLResponse)
def cotacao_nova(request: Request, solicitacao: str = "", u: Usuario = Depends(so_admin), db: Session = Depends(get_db)):
    s = db.scalar(select(SolicitacaoCompra).where(SolicitacaoCompra.numero == _int(solicitacao))) if _int(solicitacao) else None
    return render(request, "compras_cotacao_nova.html", u=u, s=s, fornecedores=_fornecedores(db), produtos=_produtos(db),
                  prazo=_hoje() + timedelta(days=config.COMPRAS_PRAZO_COTACAO))


@app.post("/compras/cotacoes", dependencies=[Depends(checar_csrf)])
def cotacao_criar(request: Request, titulo: str = Form(""), prazo: str = Form(""), observacao: str = Form(""),
                  solicitacao: str = Form(""), fornecedores_ids: list[str] = Form(default=[]),
                  descricao: list[str] = Form(default=[]), quantidade: list[str] = Form(default=[]),
                  unidade: list[str] = Form(default=[]), catalogo: list[str] = Form(default=[]), enviar: str = Form(""),
                  u: Usuario = Depends(so_admin), db: Session = Depends(get_db)):
    s = db.scalar(select(SolicitacaoCompra).where(SolicitacaoCompra.numero == _int(solicitacao))) if _int(solicitacao) else None
    try:
        itens = compras.itens_do_form(descricao, quantidade, unidade, [], catalogo)
        fs = [f for f in (db.get(Fornecedor, _int(x)) for x in fornecedores_ids if _int(x)) if f]
        c = compras.criar_cotacao(db, u, titulo or (f"Material da {s.numero_fmt}" if s else "Cotação"), itens, fs,
                                  _data(prazo), observacao, s)
    except compras.ErroCompra as e:
        flash(request, str(e), "erro")
        return voltar("/compras/cotacoes/nova" + (f"?solicitacao={s.numero}" if s else ""))
    msg = f"Cotação {c.numero_fmt} criada."
    if enviar:
        n, probs = compras.enviar_cotacao(db, c, base_url(request))
        msg += f" E-mail enviado a {n} fornecedor(es)." + (f" Não enviado: {'; '.join(probs)}." if probs else "")
    flash(request, msg, "ok" if not enviar or n else "aviso")
    return voltar(f"/compras/cotacoes/{c.numero}")


def _cot(db, numero_c) -> Cotacao:
    c = db.scalar(select(Cotacao).where(Cotacao.numero == numero_c))
    if not c:
        raise HTTPException(404, "Cotação não encontrada.")
    return c


@app.get("/compras/cotacoes/{numero_c}", response_class=HTMLResponse)
def cotacao_ver(request: Request, numero_c: int, u: Usuario = Depends(so_admin), db: Session = Depends(get_db)):
    c = _cot(db, numero_c)
    ja = {cf.fornecedor_id for cf in c.fornecedores}
    return render(request, "compras_cotacao.html", u=u, c=c, cmp=compras.comparar(c), base=base_url(request),
                  outros=[f for f in _fornecedores(db) if f.id not in ja],
                  compra=db.get(Compra, c.compra_id) if c.compra_id else None)


@app.post("/compras/cotacoes/{numero_c}/acao", dependencies=[Depends(checar_csrf)])
async def cotacao_acao(request: Request, numero_c: int, u: Usuario = Depends(so_admin), db: Session = Depends(get_db)):
    c = _cot(db, numero_c)
    f = await request.form()
    op = f.get("operacao") or ""
    volta = f"/compras/cotacoes/{numero_c}"
    try:
        if op == "enviar":
            n, probs = compras.enviar_cotacao(db, c, base_url(request), so_pendentes=not f.get("todos"))
            flash(request, f"E-mail enviado a {n} fornecedor(es)." + (f" Não enviado: {'; '.join(probs)}." if probs else ""),
                  "ok" if n else "aviso")
        elif op == "incluir":
            fo = db.get(Fornecedor, _int(f.get("fornecedor_id")) or 0)
            if not fo or c.status != "aberta":
                raise compras.ErroCompra("Escolha o fornecedor.")
            c.fornecedores.append(CotacaoFornecedor(fornecedor_id=fo.id, fornecedor=fo, token=secrets.token_urlsafe(24)))
            db.commit()
            flash(request, f"{fo.exibicao} incluído na cotação. Envie o e-mail ou lance os preços.")
        elif op == "lancar":                     # resposta recebida por telefone/WhatsApp
            cf = db.get(CotacaoFornecedor, _int(f.get("cf_id")) or 0)
            if not cf or cf.cotacao_id != c.id:
                raise HTTPException(404)
            compras.responder(db, cf, _precos_do_form(f, c), _cent(f.get("frete")), _int(f.get("prazo_dias")),
                              f.get("condicoes") or "", f.get("observacao") or "", u.nome, lancado_por=u)
            flash(request, f"Preços de {cf.fornecedor.exibicao} lançados.")
        elif op == "escolher":
            cf = db.get(CotacaoFornecedor, _int(f.get("cf_id")) or 0)
            if not cf:
                raise HTTPException(404)
            p = compras.escolher(db, u, c, cf, f.get("justificativa") or "", _hoje())
            flash(request, f"{cf.fornecedor.exibicao} escolhido. Compra {p.numero_fmt} criada: anexe a nota e registre o pagamento.")
            return voltar(f"/compras/{p.numero}")
        elif op == "cancelar":
            c.status = "cancelada"
            if c.solicitacao and c.solicitacao.status == "cotacao":
                c.solicitacao.status = "aprovada"
            db.commit()
            flash(request, "Cotação cancelada.")
        else:
            raise compras.ErroCompra("Operação inválida.")
    except compras.ErroCompra as e:
        flash(request, str(e), "erro")
    return voltar(volta)


def _cent(v):
    try:
        return centavos(v) if (v or "").strip() else None
    except (ValueError, TypeError):
        return None


def _precos_do_form(f, c) -> dict:
    out = {}
    for it in c.itens:
        v = _cent(f.get(f"preco_{it.id}"))
        if v is not None:
            out[str(it.id)] = v
    return out


# ------------------------------------------------------------------ página pública do fornecedor
def _cf_publico(db, token) -> CotacaoFornecedor:
    cf = db.scalar(select(CotacaoFornecedor).where(CotacaoFornecedor.token == token)) if token and len(token) >= 20 else None
    if not cf or cf.cotacao.status == "cancelada":
        raise HTTPException(404, "Cotação não encontrada.")
    return cf


@app.get("/cotacao/{token}", response_class=HTMLResponse, dependencies=[Depends(limite_publico)])
def cotacao_publica(request: Request, token: str, db: Session = Depends(get_db)):
    cf = _cf_publico(db, token)
    return render(request, "cotacao_publica.html", cf=cf, c=cf.cotacao, aberta=cf.cotacao.status == "aberta")


@app.post("/cotacao/{token}", dependencies=[Depends(limite_publico), Depends(checar_csrf)])
async def cotacao_publica_responder(request: Request, token: str, db: Session = Depends(get_db)):
    cf = _cf_publico(db, token)
    f = await request.form()
    try:
        compras.responder(db, cf, _precos_do_form(f, cf.cotacao), _cent(f.get("frete")), _int(f.get("prazo_dias")),
                          f.get("condicoes") or "", f.get("observacao") or "", f.get("respondente") or "")
    except compras.ErroCompra as e:
        flash(request, str(e), "erro")
        return voltar(f"/cotacao/{token}")
    from . import avisos
    avisos.avisar_equipe(f"[Compras] {cf.fornecedor.exibicao} respondeu a cotação {cf.cotacao.numero_fmt}",
                         f"Total: {brl(cf.total(cf.cotacao.itens))}.\n\n{config.URL_PUBLICA or ''}/compras/cotacoes/{cf.cotacao.numero}\n")
    flash(request, "Cotação enviada. Obrigado! Você pode corrigir os valores por este mesmo link enquanto a cotação estiver aberta.")
    return voltar(f"/cotacao/{token}")


# ================================================================== compras
@app.get("/compras/nova", response_class=HTMLResponse)
def compra_nova(request: Request, solicitacao: str = "", xml: str = "", fornecedor: str = "", nota: str = "",
                u: Usuario = Depends(so_admin),
                db: Session = Depends(get_db)):
    s = db.scalar(select(SolicitacaoCompra).where(SolicitacaoCompra.numero == _int(solicitacao))) if _int(solicitacao) else None
    nf, forn_nf = None, None
    if xml and xml.isalnum() and len(xml) <= 40 and (PASTA_XML / f"{xml}.xml").exists():
        nf = compras.ler_nfe((PASTA_XML / f"{xml}.xml").read_bytes())
        doc = compras._dig(nf["emitente"]["cnpj"])
        forn_nf = db.scalar(select(Fornecedor).where(Fornecedor.documento == doc)) if doc else None
        for it in nf["itens"]:
            it["catalogo_id"] = compras.sugerir_catalogo(db, forn_nf.id if forn_nf else None, it["codigo"], it["descricao"])
    itens_sol = [{"descricao": i.descricao, "quantidade": i.quantidade, "unidade": i.unidade, "valor": i.valor_estimado,
                  "catalogo_id": i.catalogo_id} for i in s.itens] if s else []
    ja = _compra_da_chave(db, nf["chave"]) if nf else None
    return render(request, "compras_nova.html", u=u, s=s, nf=nf, itens_sol=itens_sol, ja=ja, nota=_int(nota) or "", xml=xml if nf else "", forn_nf=forn_nf,
                  fornecedores=_fornecedores(db), produtos=_produtos(db), hoje=_hoje(), f_fornecedor=_int(fornecedor))


@app.post("/compras/nova/xml", dependencies=[Depends(checar_csrf)])
async def compra_ler_xml(request: Request, arquivo: UploadFile = File(None), solicitacao: str = Form(""),
                         u: Usuario = Depends(so_admin)):
    dados = (await arquivo.read(5_000_001)) if arquivo else b""
    volta = "/compras/nova" + (f"?solicitacao={solicitacao}" if _int(solicitacao) else "")
    if not dados or len(dados) > 5_000_000:
        flash(request, "Escolha o arquivo XML da nota (até 5 MB).", "erro")
        return voltar(volta)
    try:
        compras.ler_nfe(dados)
    except compras.ErroCompra as e:
        flash(request, str(e), "erro")
        return voltar(volta)
    PASTA_XML.mkdir(parents=True, exist_ok=True)
    tok = secrets.token_hex(12)
    (PASTA_XML / f"{tok}.xml").write_bytes(dados)
    return voltar(f"/compras/nova?xml={tok}" + (f"&solicitacao={solicitacao}" if _int(solicitacao) else ""))


@app.post("/compras/salvar", dependencies=[Depends(checar_csrf)])
async def compra_salvar(request: Request, u: Usuario = Depends(so_admin), db: Session = Depends(get_db)):
    f = await request.form()
    lista = lambda k: [str(x) for x in f.getlist(k)]
    g = lambda k: (f.get(k) or "").strip() if isinstance(f.get(k) or "", str) else ""
    s = db.scalar(select(SolicitacaoCompra).where(SolicitacaoCompra.numero == _int(g("solicitacao")))) if _int(g("solicitacao")) else None
    xml = g("xml")
    volta = "/compras/nova?" + "&".join(x for x in (f"solicitacao={s.numero}" if s else "", f"xml={xml}" if xml else "") if x)
    try:
        nf = None
        if xml and xml.isalnum() and (PASTA_XML / f"{xml}.xml").exists():
            dados = (PASTA_XML / f"{xml}.xml").read_bytes()
            nf = compras.ler_nfe(dados)
            nf["_xml"] = dados.decode("utf-8", "replace")
        if nf and _compra_da_chave(db, nf["chave"]):
            raise compras.ErroCompra(f"Esta nota já foi lançada na compra {_compra_da_chave(db, nf['chave']).numero_fmt}.")
        fo = db.get(Fornecedor, _int(g("fornecedor_id")) or 0)
        if not fo and nf:
            fo = compras.achar_ou_criar_fornecedor(db, nf["emitente"])
        itens = compras.itens_do_form(lista("descricao"), lista("quantidade"), lista("unidade"), lista("valor"),
                                      lista("catalogo"), codigos=lista("codigo"), ncms=lista("ncm"))
        ch = _chamado(db, g("chamado"), u)
        arq = None
        up = f.get("arquivo")
        if up is not None and getattr(up, "filename", ""):
            arq = _salvar_arquivo(up)
        p = compras.registrar(db, u, fo, itens, _data(g("data"), _hoje()), destino=g("destino") or "estoque", chamado=ch,
                              frete=_cent(g("frete")) or 0, desconto=_cent(g("desconto")) or 0, nf=nf, nf_arquivo=arq,
                              observacao=g("observacao"), solicitacao=s, pagamento=g("pagamento") or "nao",
                              forma=g("forma") or "pix",
                              vencimento=_data(g("vencimento")) or (None if nf and nf["duplicatas"] else _hoje()))
        if not nf and g("nf_numero"):
            p.nf_numero = g("nf_numero")[:20]
            db.commit()
    except HTTPException as e:
        db.rollback()
        flash(request, str(e.detail), "erro")
        return voltar(volta)
    except compras.ErroCompra as e:
        db.rollback()
        flash(request, str(e), "erro")
        return voltar(volta)
    if xml:
        (PASTA_XML / f"{xml}.xml").unlink(missing_ok=True)
    if p.nf_chave:                                   # nota que veio da SEFAZ: marca como lançada
        from .models import NotaRecebida
        nr = db.scalar(select(NotaRecebida).where(NotaRecebida.chave == p.nf_chave))
        if nr:
            nr.compra_id, nr.status = p.id, "lancada"
            db.commit()
    flash(request, f"Compra {p.numero_fmt} registrada: {brl(p.total)}." + (
        " Quando o material chegar, confira em “Receber”." if p.status == "comprada" else ""))
    return voltar(f"/compras/{p.numero}")


def _compra_da_chave(db, chave):
    return db.scalar(select(Compra).where(Compra.nf_chave == chave, Compra.status != "cancelada")) if chave else None


def _compra(db, numero_pc) -> Compra:
    p = db.scalar(select(Compra).where(Compra.numero == numero_pc))
    if not p:
        raise HTTPException(404, "Compra não encontrada.")
    return p


# ================================================================== notas da SEFAZ (Distribuição DF-e)
from . import nfe_dist  # noqa: E402
from .models import MANIFESTACOES, STATUS_NOTA_RECEBIDA, DistDFeControle, NotaRecebida  # noqa: E402
from .nfe import ErroNfe  # noqa: E402

tpl.env.globals.update(STATUS_NOTA_RECEBIDA=STATUS_NOTA_RECEBIDA, MANIFESTACOES=MANIFESTACOES,
                       notas_sefaz_pendentes=lambda u=None: _notas_pendentes(u))


def _notas_pendentes(u=None) -> int:
    if not u or u.papel != "admin" or not nfe_dist.ligado():
        return 0
    from .db import SessionLocal
    try:
        with SessionLocal() as db:
            return len(db.scalars(select(NotaRecebida.id).where(NotaRecebida.status.in_(("resumo", "completa")),
                                                                 NotaRecebida.situacao == "autorizada")).all())
    except Exception:  # noqa: BLE001
        return 0


@app.get("/compras/notas-sefaz", response_class=HTMLResponse)
def notas_sefaz(request: Request, status: str = "pendentes", u: Usuario = Depends(so_admin), db: Session = Depends(get_db)):
    st = select(NotaRecebida).order_by(NotaRecebida.emissao.desc().nulls_last(), NotaRecebida.id.desc()).limit(300)
    if status == "pendentes":
        st = st.where(NotaRecebida.status.in_(("resumo", "completa")))
    elif status in STATUS_NOTA_RECEBIDA:
        st = st.where(NotaRecebida.status == status)
    elif status == "canceladas":
        st = st.where(NotaRecebida.situacao == "cancelada")
    ctrl = db.scalar(select(DistDFeControle).where(DistDFeControle.ambiente == nfe_dist.ambiente()))
    from . import certificado
    return render(request, "compras_notas_sefaz.html", u=u, notas=db.scalars(st).all(), status=status, ctrl=ctrl,
                  ligado=nfe_dist.ligado(), amb=nfe_dist.ambiente(), tem_cert=bool(certificado.bruto()))


def _nr(db, nid) -> NotaRecebida:
    n = db.get(NotaRecebida, nid)
    if not n:
        raise HTTPException(404, "Nota não encontrada.")
    return n


@app.post("/compras/notas-sefaz/buscar", dependencies=[Depends(checar_csrf)])
def notas_sefaz_buscar(request: Request, u: Usuario = Depends(so_admin), db: Session = Depends(get_db)):
    try:
        r = nfe_dist.buscar(db)
        partes = [r["msg"]] if r["msg"] else [f"{r['novas']} nota(s) nova(s)." if r["novas"] else "Nenhuma nota nova na SEFAZ."]
        if r["ciencia"]:
            partes.append(f"Ciência dada em {r['ciencia']}.")
        if r["baixadas"]:
            partes.append(f"{r['baixadas']} XML(s) completo(s) baixado(s).")
        flash(request, " ".join(partes))
    except ErroNfe as e:
        flash(request, str(e), "erro")
    return voltar("/compras/notas-sefaz")


@app.post("/compras/notas-sefaz/{nid}", dependencies=[Depends(checar_csrf)])
def nota_sefaz_acao(request: Request, nid: int, operacao: str = Form(...), justificativa: str = Form(""),
                    u: Usuario = Depends(so_admin), db: Session = Depends(get_db)):
    n = _nr(db, nid)
    try:
        if operacao in nfe_dist.EVENTOS:
            nfe_dist.manifestar(db, n, operacao, justificativa)
            if operacao == "ciencia":
                try:
                    nfe_dist.baixar_xml(db, n)
                except ErroNfe as e:
                    n.erro = str(e)[:300]
            db.commit()
            flash(request, f"{MANIFESTACOES[operacao]} registrada na SEFAZ." + (
                " XML completo baixado." if operacao == "ciencia" and n.xml else ""))
        elif operacao == "baixar":
            ok = nfe_dist.baixar_xml(db, n)
            db.commit()
            flash(request, "XML completo baixado." if ok else (n.erro or "XML ainda não liberado."), "ok" if ok else "aviso")
        elif operacao == "ignorar":
            n.status = "ignorada"
            db.commit()
            flash(request, "Nota ignorada (não é compra para lançar).")
        elif operacao == "reabrir":
            n.status = "completa" if n.xml else "resumo"
            db.commit()
            flash(request, "Nota de volta para lançar.")
        elif operacao == "lancar":
            if not n.xml:
                raise compras.ErroCompra("Ainda não há o XML completo desta nota: dê ciência e baixe o XML.")
            PASTA_XML.mkdir(parents=True, exist_ok=True)
            tok = secrets.token_hex(12)
            (PASTA_XML / f"{tok}.xml").write_text(n.xml, encoding="utf-8")
            return voltar(f"/compras/nova?xml={tok}&nota={n.id}")
        else:
            raise compras.ErroCompra("Operação inválida.")
    except (ErroNfe, compras.ErroCompra) as e:
        db.rollback()
        flash(request, str(e), "erro")
    return voltar("/compras/notas-sefaz")


@app.get("/compras/notas-sefaz/{nid}/xml")
def nota_sefaz_xml(nid: int, u: Usuario = Depends(so_admin), db: Session = Depends(get_db)):
    n = _nr(db, nid)
    if not n.xml:
        raise HTTPException(404, "XML ainda não baixado.")
    return Response(n.xml, media_type="application/xml", headers={"Content-Disposition": f'attachment; filename="NFe{n.chave}.xml"'})


@app.get("/compras/precos", response_class=HTMLResponse)
def compras_precos(request: Request, q: str = "", item: str = "", u: Usuario = Depends(so_admin),
                   db: Session = Depends(get_db)):
    h = compras.historico_precos(db, q, _int(item)) if (q.strip() or _int(item)) else {"linhas": [], "resumo": []}
    return render(request, "compras_precos.html", u=u, q=q, h=h,
                  produto=db.get(ItemCatalogo, _int(item)) if _int(item) else None)


@app.get("/compras/{numero_pc}", response_class=HTMLResponse)
def compra_ver(request: Request, numero_pc: int, u: Usuario = Depends(so_equipe), db: Session = Depends(get_db)):
    p = _compra(db, numero_pc)
    if u.papel != "admin" and not (p.solicitacao and p.solicitacao.solicitante_id == u.id) and p.status not in ("comprada", "parcial"):
        raise HTTPException(404)
    return render(request, "compras_ver.html", u=u, pc=p, contas=compras.contas_da_compra(db, p), hoje=_hoje())


@app.post("/compras/{numero_pc}/receber", dependencies=[Depends(checar_csrf)])
async def compra_receber(request: Request, numero_pc: int, u: Usuario = Depends(so_equipe), db: Session = Depends(get_db)):
    p = _compra(db, numero_pc)
    f = await request.form()
    rec = {}
    for it in p.itens:
        try:
            rec[it.id] = numero(f.get(f"rec_{it.id}") or "0", 0)
        except (ValueError, TypeError):
            rec[it.id] = 0
    try:
        compras.receber(db, u, p, rec, _data(f.get("data") or "", _hoje()), f.get("observacao") or "")
    except compras.ErroCompra as e:
        flash(request, str(e), "erro")
        return voltar(f"/compras/{numero_pc}#receber")
    destino = {"estoque": " Entrou no estoque.", "chamado": f" Entrou no estoque e foi lançado no chamado {p.chamado.numero_fmt if p.chamado else ''}.",
               "interno": ""}[p.destino]
    flash(request, ("Recebimento completo." if p.status == "recebida" else
                    f"Recebimento parcial: falta {len(p.pendentes)} item(ns).") + destino)
    return voltar(f"/compras/{numero_pc}")


@app.post("/compras/{numero_pc}/acao", dependencies=[Depends(checar_csrf)])
async def compra_acao(request: Request, numero_pc: int, u: Usuario = Depends(so_admin), db: Session = Depends(get_db)):
    p = _compra(db, numero_pc)
    f = await request.form()
    op = f.get("operacao") or ""
    try:
        if op == "pagamento":
            contas = compras.lancar_pagamento(db, u, p, f.get("pagamento") or "", forma=f.get("forma") or "pix",
                                              vencimento=_data(f.get("vencimento") or ""), hoje=_hoje())
            if not contas:
                raise compras.ErroCompra("Escolha como foi/vai ser pago.")
            db.commit()
            flash(request, "Lançado no contas a pagar.")
        elif op == "nota":
            up = f.get("arquivo")
            if up is None or not getattr(up, "filename", ""):
                raise compras.ErroCompra("Escolha o arquivo da nota (XML, PDF ou foto).")
            dados = await up.read(10_000_001)
            if dados.lstrip()[:1] == b"<":
                nf = compras.ler_nfe(dados)
                p.nf_numero, p.nf_chave, p.nf_data = nf["numero"] or None, nf["chave"] or None, nf["emissao"]
                p.nf_xml = dados.decode("utf-8", "replace")
            else:
                await up.seek(0)
                p.nf_arquivo = _salvar_arquivo(up)
                if f.get("nf_numero"):
                    p.nf_numero = str(f.get("nf_numero"))[:20]
            db.commit()
            flash(request, "Nota anexada.")
        elif op == "cancelar":
            compras.cancelar(db, p)
            flash(request, f"Compra {p.numero_fmt} cancelada.")
        else:
            raise compras.ErroCompra("Operação inválida.")
    except HTTPException as e:
        flash(request, str(e.detail), "erro")
    except compras.ErroCompra as e:
        db.rollback()
        flash(request, str(e), "erro")
    return voltar(f"/compras/{numero_pc}")


@app.get("/compras/{numero_pc}/nota")
def compra_nota(numero_pc: int, xml: str = "", u: Usuario = Depends(so_admin), db: Session = Depends(get_db)):
    p = _compra(db, numero_pc)
    if xml and p.nf_xml:
        return Response(p.nf_xml, media_type="application/xml",
                        headers={"Content-Disposition": f'attachment; filename="NF_{p.nf_chave or p.numero}.xml"'})
    if p.nf_arquivo and (PASTA_ARQ / p.nf_arquivo).exists():
        return FileResponse(PASTA_ARQ / p.nf_arquivo,
                            media_type="application/pdf" if p.nf_arquivo.endswith(".pdf") else "image/jpeg")
    raise HTTPException(404, "Sem arquivo da nota.")

