"""RH → Benefícios: cadastro com regras e apuração do mês (quem tem direito, entrega e pagamento)."""
from fastapi import Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from . import beneficios, config, folha, inter
from .auth import checar_csrf, so_admin
from .db import get_db
from .financeiro import brl, centavos
from .main import _data, _int, agora, app, flash, render, tpl, voltar
from .models import FORMAS_BENEFICIO, BeneficioConcessao, BeneficioRH, Funcionario, Usuario

tpl.env.globals.update(FORMAS_BENEFICIO=FORMAS_BENEFICIO)


def _hoje():
    return agora().date()


def _comp(mes, db):
    import re
    return mes if re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", mes or "") else folha.competencia_padrao(db, _hoje())


@app.get("/rh/beneficios", response_class=HTMLResponse)
def rh_beneficios(request: Request, mes: str = "", editar: str = "", u: Usuario = Depends(so_admin),
                  db: Session = Depends(get_db)):
    comp = _comp(mes, db)
    lista = db.scalars(select(BeneficioRH).order_by(BeneficioRH.ativo.desc(), BeneficioRH.nome)).all()
    fus = db.scalars(select(Funcionario).where(Funcionario.ativo).order_by(Funcionario.nome)).all()
    ed = db.get(BeneficioRH, _int(editar)) if _int(editar) else None
    return render(request, "rh_beneficios.html", u=u, lista=lista, funcionarios=fus, ed=ed, comp=comp,
                  apuracao=beneficios.apuracao(db, comp, _hoje()), comp_rotulo=folha.comp_rotulo,
                  ant=folha._mes_mais(comp, -1), prox=folha._mes_mais(comp, 1), hoje=_hoje(),
                  pix_ok=bool(config.FOLHA_PIX_INTER and inter.configurado()))


@app.post("/rh/beneficios/salvar", dependencies=[Depends(checar_csrf)])
def rh_beneficio_salvar(request: Request, bid: str = Form(""), nome: str = Form(""), descricao: str = Form(""),
                        forma: str = Form("entrega"), valor: str = Form(""), max_atrasos: str = Form(""),
                        max_faltas: str = Form(""), funcionarios: list[str] = Form(default=[]), ativo: str = Form(""),
                        u: Usuario = Depends(so_admin), db: Session = Depends(get_db)):
    b = db.get(BeneficioRH, _int(bid)) if _int(bid) else BeneficioRH()
    if not nome.strip():
        flash(request, "Informe o nome do benefício.", "erro")
        return voltar("/rh/beneficios#form")
    try:
        v = centavos(valor) if valor.strip() else 0
    except (ValueError, TypeError):
        flash(request, "Valor inválido.", "erro")
        return voltar("/rh/beneficios#form")
    if forma in ("folha", "pix") and v <= 0:
        flash(request, "Benefício em dinheiro precisa de valor.", "erro")
        return voltar("/rh/beneficios#form")
    b.nome, b.descricao = nome.strip()[:80], descricao.strip()[:300] or None
    b.forma = forma if forma in FORMAS_BENEFICIO else "entrega"
    b.valor = max(v, 0)
    b.max_atrasos = _int(max_atrasos) or None
    b.max_faltas = _int(max_faltas) or None
    b.funcionarios = [int(x) for x in funcionarios if _int(x)] or None
    b.ativo = bool(ativo) if b.id else True
    db.add(b)
    db.commit()
    flash(request, f"Benefício “{b.nome}” salvo.")
    return voltar("/rh/beneficios")


def _alvo(db, bid, fid):
    b, fu = db.get(BeneficioRH, _int(bid) or 0), db.get(Funcionario, _int(fid) or 0)
    if not b or not fu:
        raise HTTPException(404)
    return b, fu


@app.post("/rh/beneficios/acao", dependencies=[Depends(checar_csrf)])
def rh_beneficio_acao(request: Request, operacao: str = Form(...), beneficio_id: str = Form(""),
                      funcionario_id: str = Form(""), mes: str = Form(""), motivo: str = Form(""), data: str = Form(""),
                      u: Usuario = Depends(so_admin), db: Session = Depends(get_db)):
    comp = _comp(mes, db)
    b, fu = _alvo(db, beneficio_id, funcionario_id)
    volta = f"/rh/beneficios?mes={comp}#apuracao"
    try:
        if operacao in ("conceder", "negar", "regra"):
            if operacao == "negar" and not motivo.strip():
                raise beneficios.ErroBeneficio("Informe o motivo para negar.")
            beneficios.decidir(db, b, fu, comp, operacao if operacao != "regra" else "", motivo, u.id)
            msg = {"conceder": f"{b.nome} concedido a {fu.nome} mesmo fora da regra.",
                   "negar": f"{b.nome} negado a {fu.nome}.", "regra": "Voltou a valer a regra."}[operacao]
        elif operacao == "entregar":
            beneficios.entregar(db, b, fu, comp, _data(data, _hoje()), u.id)
            msg = f"{b.nome} entregue a {fu.nome}."
        elif operacao in ("pagar_pix", "pagar_registro"):
            c, p = beneficios.pagar(db, b, fu, comp, _hoje(), por_pix=operacao == "pagar_pix", autor_id=u.id)
            if p.status == "falhou":
                raise beneficios.ErroBeneficio(f"O Pix não saiu: {p.erro}")
            msg = f"{b.nome} de {brl(b.valor)} para {fu.nome}: " + (
                "Pix enviado." if p.status == "pago" and p.forma == "pix_inter" else
                p.erro if p.status == "pendente" else "registrado como pago.")
        elif operacao == "desfazer":
            c = beneficios.concessao(db, b, fu, comp)
            if c:
                beneficios.desfazer(db, c)
            msg = "Entrega desfeita."
        else:
            raise beneficios.ErroBeneficio("Operação inválida.")
    except beneficios.ErroBeneficio as e:
        flash(request, str(e), "erro")
        return voltar(volta)
    flash(request, msg)
    return voltar(volta)
