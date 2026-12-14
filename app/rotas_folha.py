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


def _comp(mes: str, hoje: date, db=None) -> str:
    import re
    if re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", mes or ""):
        return mes
    return folha.competencia_padrao(db, hoje) if db is not None else folha.competencia_de(hoje)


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
    comp = _comp(mes, hoje, db)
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
                  funcionarios=[ln["fu"] for ln in linhas], agendados=folha.agendados(db),
                  pagamento_em=folha.dia_pagamento(type("F", (), {"dia_pagamento": 10})(), comp),
                  he_fecha=folha.he_fecha(comp), proxima_he=folha.proxima_he(comp), comp_rotulo=folha.comp_rotulo)


@app.post("/rh/folha/lancar", dependencies=[Depends(checar_csrf)])
def rh_folha_lancar(request: Request, funcionario_id: str = Form(""), tipo: str = Form("adiantamento"),
                    valor: str = Form(""), data: str = Form(""), descricao: str = Form(""), como: str = Form("manual"),
                    data_agendada: str = Form(""),
                    u: Usuario = Depends(so_admin), db: Session = Depends(get_db)):
    fu = db.get(Funcionario, _int(funcionario_id) or 0)
    try:
        if not fu:
            raise folha.ErroFolha("Escolha o funcionário.")
        try:
            v = centavos(valor)
        except (ValueError, TypeError):
            raise folha.ErroFolha("Valor inválido.")
        agendar = como == "agendar"
        p = folha.lancar(db, fu, tipo, v, _hoje(), data=_data(data_agendada if agendar else data), descricao=descricao,
                         por_pix=como == "pix", agendar=agendar, autor_id=u.id)
    except folha.ErroFolha as e:
        flash(request, str(e), "erro")
        return voltar("/rh/folha")
    if p.status == "agendado":
        flash(request, f"{TIPOS_PAGAMENTO_RH[p.tipo]} de {brl(p.valor)} para {p.funcionario.nome} agendado para "
                       f"{p.data:%d/%m/%Y}. No dia, o Nexus avisa e o Pix só sai quando você aprovar."
              + (f" {p.erro}" if p.erro else ""), "ok" if not p.erro else "aviso")
        return voltar("/rh/folha#agendados")
    flash(request, *_resultado(p))
    return voltar("/rh/folha")


@app.post("/rh/folha/salario", dependencies=[Depends(checar_csrf)])
def rh_folha_salario(request: Request, funcionario_id: str = Form(""), mes: str = Form(""), como: str = Form("manual"),
                     data: str = Form(""), confere: str = Form(""), u: Usuario = Depends(so_admin),
                     db: Session = Depends(get_db)):
    hoje = _hoje()
    comp = _comp(mes, hoje, db)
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


@app.post("/rh/folha/{pid}/aprovar", dependencies=[Depends(checar_csrf)])
def rh_folha_aprovar(request: Request, pid: int, u: Usuario = Depends(so_admin), db: Session = Depends(get_db)):
    p = _pag(db, pid)
    try:
        folha.aprovar_agendado(db, p, _hoje())
    except folha.ErroFolha as e:
        flash(request, str(e), "erro")
        return voltar("/rh/folha#agendados")
    flash(request, *_resultado(p))
    return voltar("/rh/folha")


@app.post("/rh/folha/{pid}/cancelar", dependencies=[Depends(checar_csrf)])
def rh_folha_cancelar(request: Request, pid: int, u: Usuario = Depends(so_admin), db: Session = Depends(get_db)):
    p = _pag(db, pid)
    try:
        folha.cancelar(db, p, _hoje())
        flash(request, "Lançamento cancelado.")
    except folha.ErroFolha as e:
        flash(request, str(e), "erro")
    return voltar(f"/rh/folha?mes={p.data:%Y-%m}")


def _holerite(db, fu, comp, hoje, ln=None):
    ln = ln or folha.calcular(db, fu, comp, hoje)
    return {"comp": comp, "comp_rotulo": folha.comp_rotulo(comp), "salario": fu.salario or 0, "he_min": ln["he_min"],
            "he_valor": ln["he_valor"], "horas": ln["horas"], "vencimento": ln["vencimento"],
            "valor_hora": folha.valor_hora(fu), "adicional": config.FOLHA_HE_ADICIONAL,
            "beneficios": ln["beneficios"], "entregues": _entregues(db, fu, comp)}


def _entregues(db, fu, comp):
    from .models import BeneficioConcessao
    return [(c.beneficio.nome, c.entregue_em) for c in db.scalars(select(BeneficioConcessao).where(
        BeneficioConcessao.funcionario_id == fu.id, BeneficioConcessao.competencia == comp,
        BeneficioConcessao.status.in_(("entregue", "pago")))).all()]


@app.get("/rh/folha/{pid}/recibo.pdf")
def rh_folha_recibo(pid: int, u: Usuario = Depends(so_admin), db: Session = Depends(get_db)):
    p = _pag(db, pid)
    from .pdf_folha import pdf_recibo_folha
    abat = db.scalars(select(PagamentoFuncionario).where(PagamentoFuncionario.abatido_em_id == p.id)
                      .order_by(PagamentoFuncionario.data)).all()
    hol = _holerite(db, p.funcionario, p.competencia, _hoje()) if p.tipo == "salario" and p.competencia else None
    nome = "holerite" if hol else "recibo"
    return Response(pdf_recibo_folha(p, abat, hol), media_type="application/pdf",
                    headers={"Content-Disposition": f'inline; filename="{nome}_{p.id}.pdf"'})


@app.get("/rh/folha/previa.pdf")
def rh_folha_previa(funcionario: int, mes: str = "", u: Usuario = Depends(so_admin), db: Session = Depends(get_db)):
    """Holerite antes de pagar: para conferir e mostrar ao funcionário."""
    fu = db.get(Funcionario, funcionario)
    if not fu:
        raise HTTPException(404)
    hoje = _hoje()
    comp = _comp(mes, hoje, db)
    ln = folha.calcular(db, fu, comp, hoje)
    if ln["pago"]:
        return rh_folha_recibo(ln["pago"].id, u, db)
    p = PagamentoFuncionario(funcionario=fu, tipo="salario", competencia=comp, data=ln["vencimento"],
                             valor=ln["liquido"], bruto=ln["bruto"], forma="manual", status="previa")
    from .pdf_folha import pdf_recibo_folha
    return Response(pdf_recibo_folha(p, ln["descontar"], _holerite(db, fu, comp, hoje, ln), previa=True),
                    media_type="application/pdf", headers={"Content-Disposition": 'inline; filename="holerite_previa.pdf"'})
