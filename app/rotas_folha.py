"""RH → Folha de pagamento: salário do mês, adiantamentos, transporte/refeição e Pix pelo Inter."""
from datetime import date

from fastapi import Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from . import config, folha, inter
from .auth import checar_csrf, so_admin
from .db import get_db
from .financeiro import brl, centavos
from .main import _data, _int, agora, app, flash, render, tpl, voltar
from .models import STATUS_PAGAMENTO_RH, TIPOS_PAGAMENTO_RH, Funcionario, PagamentoFuncionario, Usuario

tpl.env.globals.update(TIPOS_PIX=folha.TIPOS_PIX, TIPOS_PAGAMENTO_RH=TIPOS_PAGAMENTO_RH,
                       STATUS_PAGAMENTO_RH=STATUS_PAGAMENTO_RH, folha_a_pagar=lambda: _a_pagar())


def _hoje() -> date:
    return agora().date()


def _a_pagar() -> int:
    from .db import SessionLocal
    try:
        with SessionLocal() as db:
            return folha.a_pagar_hoje(db, _hoje())
    except Exception:  # noqa: BLE001
        return 0


def _comp(mes: str, hoje: date) -> str:
    import re
    return mes if re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", mes or "") else folha.competencia_de(hoje)


def _resultado(p) -> tuple[str, str]:
    quem = p.funcionario.nome
    if p.status == "pago":
        return (f"{TIPOS_PAGAMENTO_RH[p.tipo]} de {brl(p.valor)} para {quem}: "
                + ("Pix enviado pelo Inter." if p.forma == "pix_inter" else "registrado.")), "ok"
    if p.status == "pendente":
        return f"{TIPOS_PAGAMENTO_RH[p.tipo]} de {brl(p.valor)} para {quem}: {p.erro}", "aviso"
    return f"O Pix de {brl(p.valor)} para {quem} NÃO saiu: {p.erro}", "erro"


@app.get("/rh/folha", response_class=HTMLResponse)
def rh_folha(request: Request, mes: str = "", u: Usuario = Depends(so_admin), db: Session = Depends(get_db)):
    hoje = _hoje()
    comp = _comp(mes, hoje)
    a, m = int(comp[:4]), int(comp[5:])
    ini, fim = date(a, m, 1), date(a + (m == 12), m % 12 + 1, 1)
    linhas = folha.folha(db, comp, hoje)
    hist = db.scalars(select(PagamentoFuncionario).where(PagamentoFuncionario.data >= ini, PagamentoFuncionario.data < fim)
                      .order_by(PagamentoFuncionario.data.desc(), PagamentoFuncionario.id.desc())).all()
    pix_ok = bool(config.FOLHA_PIX_INTER and inter.configurado())
    ant = f"{a - (m == 1)}-{(m - 2) % 12 + 1:02d}"
    prox = f"{a + (m == 12)}-{m % 12 + 1:02d}"
    return render(request, "rh_folha.html", u=u, linhas=linhas, hist=hist, comp=comp, hoje=hoje, pix_ok=pix_ok,
                  resumo=folha.resumo_mes(db, comp), ant=ant, prox=prox, atual=comp == folha.competencia_de(hoje),
                  funcionarios=[ln["fu"] for ln in linhas])


@app.post("/rh/folha/lancar", dependencies=[Depends(checar_csrf)])
def rh_folha_lancar(request: Request, funcionario_id: str = Form(""), tipo: str = Form("adiantamento"),
                    valor: str = Form(""), data: str = Form(""), descricao: str = Form(""), como: str = Form("manual"),
                    u: Usuario = Depends(so_admin), db: Session = Depends(get_db)):
    fu = db.get(Funcionario, _int(funcionario_id) or 0)
    try:
        if not fu:
            raise folha.ErroFolha("Escolha o funcionário.")
        try:
            v = centavos(valor)
        except (ValueError, TypeError):
            raise folha.ErroFolha("Valor inválido.")
        p = folha.lancar(db, fu, tipo, v, _hoje(), data=_data(data), descricao=descricao, por_pix=como == "pix",
                         autor_id=u.id)
    except folha.ErroFolha as e:
        flash(request, str(e), "erro")
        return voltar("/rh/folha")
    flash(request, *_resultado(p))
    return voltar("/rh/folha")


@app.post("/rh/folha/salario", dependencies=[Depends(checar_csrf)])
def rh_folha_salario(request: Request, funcionario_id: str = Form(""), mes: str = Form(""), como: str = Form("manual"),
                     data: str = Form(""), confere: str = Form(""), u: Usuario = Depends(so_admin),
                     db: Session = Depends(get_db)):
    hoje = _hoje()
    comp = _comp(mes, hoje)
    fu = db.get(Funcionario, _int(funcionario_id) or 0)
    try:
        if not fu:
            raise folha.ErroFolha("Escolha o funcionário.")
        ln = folha.calcular(db, fu, comp, hoje)
        # o valor que estava na tela precisa ser o mesmo de agora (ninguém lançou um vale no meio)
        if confere and _int(confere) != ln["liquido"]:
            raise folha.ErroFolha("O valor a pagar mudou desde que a tela foi aberta. Confira e clique de novo.")
        p = folha.pagar_salario(db, fu, comp, hoje, por_pix=como == "pix", data=_data(data), autor_id=u.id)
    except folha.ErroFolha as e:
        flash(request, str(e), "erro")
        return voltar(f"/rh/folha?mes={comp}")
    flash(request, *_resultado(p))
    return voltar(f"/rh/folha?mes={comp}")


def _pag(db, pid) -> PagamentoFuncionario:
    p = db.get(PagamentoFuncionario, pid)
    if not p:
        raise HTTPException(404, "Pagamento não encontrado.")
    return p


@app.post("/rh/folha/{pid}/consultar", dependencies=[Depends(checar_csrf)])
def rh_folha_consultar(request: Request, pid: int, u: Usuario = Depends(so_admin), db: Session = Depends(get_db)):
    p = folha.consultar(db, _pag(db, pid), _hoje())
    flash(request, *_resultado(p))
    return voltar(f"/rh/folha?mes={p.data:%Y-%m}")


@app.post("/rh/folha/{pid}/cancelar", dependencies=[Depends(checar_csrf)])
def rh_folha_cancelar(request: Request, pid: int, u: Usuario = Depends(so_admin), db: Session = Depends(get_db)):
    p = _pag(db, pid)
    try:
        folha.cancelar(db, p, _hoje())
        flash(request, "Lançamento cancelado.")
    except folha.ErroFolha as e:
        flash(request, str(e), "erro")
    return voltar(f"/rh/folha?mes={p.data:%Y-%m}")


@app.get("/rh/folha/{pid}/recibo.pdf")
def rh_folha_recibo(pid: int, u: Usuario = Depends(so_admin), db: Session = Depends(get_db)):
    p = _pag(db, pid)
    from .pdf_folha import pdf_recibo_folha
    abat = db.scalars(select(PagamentoFuncionario).where(PagamentoFuncionario.abatido_em_id == p.id)
                      .order_by(PagamentoFuncionario.data)).all()
    return Response(pdf_recibo_folha(p, abat), media_type="application/pdf",
                    headers={"Content-Disposition": f'inline; filename="recibo_{p.id}.pdf"'})
