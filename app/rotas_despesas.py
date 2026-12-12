"""Despesas por chamado e pagamento de contas pelo Inter."""
from datetime import date

from fastapi import Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from . import despesas_chamado as dc, pagar_inter
from .auth import checar_csrf, so_admin, so_equipe
from .db import get_db
from .financeiro import brl, centavos, somar_meses
from .main import _data, _int, agora, app, buscar_chamado, flash, render, tpl, voltar
from .rotas_pagar import PASTA as PASTA_PAGAR, _salvar_arquivo
from .models import TIPOS_DESPESA_CHAMADO, Chamado, Cliente, ContaPagar, DespesaChamado, Unidade, Usuario

tpl.env.globals.update(TIPOS_DESPESA_CHAMADO=TIPOS_DESPESA_CHAMADO, pagar_inter_pode=pagar_inter.pode,
                       pagar_inter_aguardando=pagar_inter.aguardando, pagar_inter_tipo=pagar_inter.tipo_do_codigo,
                       despesas_a_reembolsar=lambda: _reemb())


def _hoje() -> date:
    return agora().date()


def _reemb() -> int:
    from .db import SessionLocal
    try:
        with SessionLocal() as db:
            return dc.a_reembolsar(db)
    except Exception:  # noqa: BLE001
        return 0


# ------------------------------------------------------------------ despesas do chamado
@app.post("/chamados/{numero}/despesas", dependencies=[Depends(checar_csrf)])
def chamado_despesa(request: Request, numero: int, operacao: str = Form("lancar"), despesa_id: str = Form(""),
                    tipo: str = Form("estacionamento"), valor: str = Form(""), data: str = Form(""),
                    descricao: str = Form(""), quem: str = Form("empresa"),
                    comprovante: UploadFile | None = File(None), u: Usuario = Depends(so_equipe), db: Session = Depends(get_db)):
    ch = buscar_chamado(db, numero, u)
    volta = f"/chamados/{numero}#despesas"
    if operacao == "remover":
        d = db.get(DespesaChamado, _int(despesa_id) or 0)
        if not d or d.chamado_id != ch.id:
            raise HTTPException(404)
        if u.papel != "admin" and d.autor_id != u.id:
            flash(request, "Só quem lançou ou um administrador pode remover.", "erro"); return voltar(volta)
        if d.reembolsado_em:
            flash(request, "Essa despesa já foi reembolsada.", "erro"); return voltar(volta)
        if d.comprovante:
            (PASTA_PAGAR / d.comprovante).unlink(missing_ok=True)
        db.delete(d); db.commit()
        flash(request, "Despesa removida.")
        return voltar(volta)
    if operacao == "anexar":                           # comprovante enviado depois
        d = db.get(DespesaChamado, _int(despesa_id) or 0)
        if not d or d.chamado_id != ch.id:
            raise HTTPException(404)
        if u.papel != "admin" and d.autor_id != u.id:
            flash(request, "Só quem lançou ou um administrador pode anexar.", "erro"); return voltar(volta)
        try:
            arq = _salvar_arquivo(comprovante)
        except HTTPException as e:
            flash(request, str(e.detail), "erro"); return voltar(volta)
        if not arq:
            flash(request, "Escolha a foto ou o PDF do comprovante.", "erro"); return voltar(volta)
        if d.comprovante:
            (PASTA_PAGAR / d.comprovante).unlink(missing_ok=True)
        d.comprovante = arq
        db.commit()
        flash(request, "Comprovante anexado.")
        return voltar(volta)
    try:
        v = centavos(valor)
    except (ValueError, TypeError):
        v = 0
    if v <= 0 or tipo not in TIPOS_DESPESA_CHAMADO:
        flash(request, "Informe o tipo e o valor da despesa.", "erro"); return voltar(volta)
    try:
        arq = _salvar_arquivo(comprovante)
    except HTTPException as e:
        flash(request, str(e.detail), "erro"); return voltar(volta)
    do_bolso = quem == "eu"
    db.add(DespesaChamado(comprovante=arq, chamado_id=ch.id, tipo=tipo, valor=v, data=_data(data, _hoje()),
                          descricao=descricao.strip()[:200] or None, pago_por_id=u.id if do_bolso else None,
                          reembolsar=do_bolso, autor_id=u.id))
    db.commit()
    flash(request, f"{TIPOS_DESPESA_CHAMADO[tipo]} de {brl(v)} lançado no chamado" + (", com comprovante." if arq else ".")
          + (" Fica como reembolso a receber." if do_bolso else ""))
    return voltar(volta)


@app.get("/despesas-chamado/{did}/comprovante")
def despesa_comprovante(did: int, u: Usuario = Depends(so_equipe), db: Session = Depends(get_db)):
    d = db.get(DespesaChamado, did)
    if not d or not d.comprovante or not (PASTA_PAGAR / d.comprovante).exists():
        raise HTTPException(404)
    buscar_chamado(db, d.chamado.numero, u)            # só quem pode ver o chamado
    return FileResponse(PASTA_PAGAR / d.comprovante,
                        media_type="application/pdf" if d.comprovante.endswith(".pdf") else "image/jpeg")


@app.get("/financeiro/despesas-chamados", response_class=HTMLResponse)
def despesas_chamados(request: Request, de: str = "", ate: str = "", cliente: str = "",
                      u: Usuario = Depends(so_admin), db: Session = Depends(get_db)):
    h = _hoje()
    fim = _data(ate, h)
    ini = _data(de, date(h.year, h.month, 1))
    st = (select(DespesaChamado).join(Chamado).join(Unidade).where(DespesaChamado.data >= ini, DespesaChamado.data <= fim)
          .options(selectinload(DespesaChamado.chamado).selectinload(Chamado.unidade))
          .order_by(DespesaChamado.data.desc(), DespesaChamado.id.desc()))
    if _int(cliente):
        st = st.where(Unidade.cliente_id == _int(cliente))
    lista = db.scalars(st).all()
    clientes = {c.id: c for c in db.scalars(select(Cliente).order_by(Cliente.nome)).all()}
    por_tipo, por_cliente = {}, {}
    for d in lista:
        por_tipo[d.tipo] = por_tipo.get(d.tipo, 0) + d.valor
        cid = d.chamado.unidade.cliente_id
        por_cliente[cid] = por_cliente.get(cid, 0) + d.valor
    pend = db.scalars(select(DespesaChamado).where(DespesaChamado.reembolsar.is_(True),
                                                   DespesaChamado.reembolsado_em.is_(None))
                      .order_by(DespesaChamado.data)).all()
    return render(request, "fin_despesas_chamados.html", u=u, lista=lista, ini=ini, fim=fim, clientes=clientes,
                  por_tipo=sorted(por_tipo.items(), key=lambda x: -x[1]),
                  por_cliente=sorted(por_cliente.items(), key=lambda x: -x[1]), total=sum(d.valor for d in lista),
                  pend=pend, f_cliente=_int(cliente))


@app.post("/financeiro/despesas-chamados/reembolsar", dependencies=[Depends(checar_csrf)])
def despesas_reembolsar(request: Request, ids: list[str] = Form(default=[]), u: Usuario = Depends(so_admin),
                        db: Session = Depends(get_db)):
    n, tot = 0, 0
    for i in ids:
        d = db.get(DespesaChamado, _int(i) or 0)
        if d and d.reembolsar and not d.reembolsado_em:
            d.reembolsado_em = _hoje()
            n, tot = n + 1, tot + d.valor
    db.commit()
    flash(request, f"{n} despesa(s) marcada(s) como reembolsada(s): {brl(tot)}." if n else "Marque as despesas reembolsadas.",
          "ok" if n else "erro")
    return voltar("/financeiro/despesas-chamados")


# ------------------------------------------------------------------ contas a pagar pelo Inter
@app.post("/financeiro/pagar/{cid}/inter", dependencies=[Depends(checar_csrf)])
def pagar_pelo_inter(request: Request, cid: int, operacao: str = Form("pagar"), confere: str = Form(""),
                     voltar_para: str = Form("/financeiro/pagar"), u: Usuario = Depends(so_admin),
                     db: Session = Depends(get_db)):
    from .seguranca import destino_interno
    volta = destino_interno(voltar_para, "/financeiro/pagar")
    c = db.get(ContaPagar, cid)
    if not c:
        raise HTTPException(404)
    try:
        if operacao == "consultar":
            pagar_inter.consultar(db, c, _hoje())
        else:
            if confere and _int(confere) != c.valor:
                raise pagar_inter.ErroPagar("O valor da conta mudou desde que a tela foi aberta. Confira e clique de novo.")
            pagar_inter.pagar(db, c, _hoje())
    except pagar_inter.ErroPagar as e:
        flash(request, str(e), "erro")
        return voltar(volta)
    quem = c.fornecedor or c.descricao
    if c.status == "pago":
        flash(request, f"Pago pelo Inter: {quem} — {brl(c.valor)}.")
    elif c.inter_status == "FALHOU":
        flash(request, f"O pagamento de {quem} NÃO saiu: {c.inter_erro}", "erro")
    else:
        flash(request, f"{quem}: {c.inter_erro}", "aviso")
    return voltar(volta)
