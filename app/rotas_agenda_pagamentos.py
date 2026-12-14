"""Financeiro → Agenda de pagamentos: calendário do mês com o que sai (contas, recorrentes previstas, salários,
Pix agendados) e o que entra (contas a receber), com o saldo previsto do mês."""
import calendar
from datetime import date, timedelta

from fastapi import Depends, Request
from fastapi.responses import HTMLResponse
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from . import folha, pagar
from .auth import so_admin
from .db import get_db
from .financeiro import somar_meses
from .main import agora, app, render
from .models import ContaPagar, Funcionario, Titulo, TIPOS_PAGAMENTO_RH, Usuario

MESES = ["janeiro", "fevereiro", "março", "abril", "maio", "junho", "julho", "agosto", "setembro", "outubro",
         "novembro", "dezembro"]


def eventos_do_mes(db, ini: date, fim: date, hoje: date) -> list:
    ev = []
    # contas a pagar (inclui as despesas da folha já pagas, que viram conta paga)
    for c in db.scalars(select(ContaPagar).where(ContaPagar.vencimento >= ini, ContaPagar.vencimento <= fim,
                                                 ContaPagar.status != "cancelado")).all():
        pago = c.status == "pago"
        ev.append({"data": c.vencimento, "lado": "saida", "tipo": "pago" if pago else ("vencido" if c.vencimento < hoje else "saida"),
                   "titulo": c.fornecedor or c.descricao, "detalhe": c.descricao, "valor": c.valor_pago if pago else c.valor,
                   "situacao": "pago" if pago else "aberto", "link": f"/financeiro/pagar?editar={c.id}#editar",
                   "origem": "Conta a pagar"})
    # despesas recorrentes ainda não lançadas no mês (previstas)
    for d in pagar.pendentes(db, ini):
        venc = somar_meses(ini, 0, d.dia_vencimento)
        ev.append({"data": venc, "lado": "saida", "tipo": "previsto", "titulo": d.fornecedor or d.descricao,
                   "detalhe": f"{d.descricao} (recorrente, ainda não lançada)", "valor": d.valor, "situacao": "previsto",
                   "link": f"/financeiro/pagar/recorrentes?editar={d.id}#form", "origem": "Despesa recorrente"})
    # salários cujo pagamento cai neste mês (ainda não pagos; os pagos já viraram conta paga)
    comp = folha.competencia_de(ini)
    comp_paga = folha._mes_mais(comp, -1) if folha.config.FOLHA_PAGA_MES_SEGUINTE else comp
    for fu in db.scalars(select(Funcionario).where(Funcionario.ativo, Funcionario.salario > 0)).all():
        if not folha.na_competencia(fu, comp_paga):
            continue
        ln = folha.calcular(db, fu, comp_paga, hoje)
        if ln["pago"] or ln["liquido"] <= 0:
            continue
        ev.append({"data": ln["vencimento"], "lado": "saida", "tipo": "vencido" if ln["vencimento"] < hoje else "folha",
                   "titulo": f"Salário — {fu.nome}", "detalhe": f"Folha de {folha.comp_rotulo(comp_paga)} (líquido)",
                   "valor": ln["liquido"], "situacao": "aberto", "link": f"/rh/folha?mes={comp_paga}", "origem": "Folha"})
    # Pix da folha agendados
    for p in folha.agendados(db):
        if ini <= p.data <= fim:
            ev.append({"data": p.data, "lado": "saida", "tipo": "folha", "titulo": f"{TIPOS_PAGAMENTO_RH[p.tipo]} — {p.funcionario.nome}",
                       "detalhe": "Pix agendado (sai com a sua aprovação)", "valor": p.valor, "situacao": "aberto",
                       "link": "/rh/folha#agendados", "origem": "Folha"})
    # contas a receber
    for t in db.scalars(select(Titulo).where(Titulo.vencimento >= ini, Titulo.vencimento <= fim, Titulo.status != "cancelado")
                        .options(selectinload(Titulo.cliente_fiscal))).all():
        pago = t.status == "pago"
        ev.append({"data": t.vencimento, "lado": "entrada", "tipo": "recebido" if pago else "entrada",
                   "titulo": t.cliente_fiscal.nome if t.cliente_fiscal else t.descricao, "detalhe": t.descricao,
                   "valor": (t.valor_pago or t.valor) if pago else t.valor, "situacao": "pago" if pago else "aberto",
                   "link": f"/financeiro/receber?situacao=todos&de={t.vencimento}&ate={t.vencimento}", "origem": "Conta a receber"})
    ev.sort(key=lambda e: (e["data"], e["lado"] != "entrada", -e["valor"]))
    return ev


@app.get("/financeiro/agenda-pagamentos", response_class=HTMLResponse)
def agenda_pagamentos(request: Request, mes: str = "", ver: str = "todos", u: Usuario = Depends(so_admin),
                      db: Session = Depends(get_db)):
    hoje = agora().date()
    try:
        ano, m = (int(x) for x in mes.split("-")) if mes else (hoje.year, hoje.month)
        ini = date(ano, m, 1)
    except ValueError:
        ini = date(hoje.year, hoje.month, 1)
    fim = date(ini.year, ini.month, calendar.monthrange(ini.year, ini.month)[1])
    todos = eventos_do_mes(db, ini, fim, hoje)
    ver = ver if ver in ("todos", "saidas", "entradas") else "todos"
    lista = [e for e in todos if ver == "todos" or (ver == "saidas") == (e["lado"] == "saida")]
    por_dia = {}
    for e in lista:
        por_dia.setdefault(e["data"], []).append(e)
    tot = {"pagar": sum(e["valor"] for e in todos if e["lado"] == "saida" and e["situacao"] != "pago"),
           "pago": sum(e["valor"] for e in todos if e["lado"] == "saida" and e["situacao"] == "pago"),
           "receber": sum(e["valor"] for e in todos if e["lado"] == "entrada" and e["situacao"] != "pago"),
           "recebido": sum(e["valor"] for e in todos if e["lado"] == "entrada" and e["situacao"] == "pago")}
    tot["saldo"] = tot["receber"] + tot["recebido"] - tot["pagar"] - tot["pago"]
    dia_tot = {d: {"sai": sum(e["valor"] for e in es if e["lado"] == "saida"),
                   "entra": sum(e["valor"] for e in es if e["lado"] == "entrada")} for d, es in por_dia.items()}
    semanas = calendar.Calendar(firstweekday=6).monthdatescalendar(ini.year, ini.month)
    ant = (ini - timedelta(days=1)).replace(day=1)
    prox = fim + timedelta(days=1)
    return render(request, "fin_agenda_pagamentos.html", u=u, semanas=semanas, por_dia=por_dia, dia_tot=dia_tot, ini=ini,
                  hoje=hoje, tot=tot, ver=ver, titulo_mes=f"{MESES[ini.month - 1]} de {ini.year}",
                  ant=f"{ant:%Y-%m}", prox=f"{prox:%Y-%m}", mes=f"{ini:%Y-%m}",
                  dias_lista=sorted(por_dia.items()))
