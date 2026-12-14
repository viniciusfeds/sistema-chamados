"""Financeiro → Planilha de pagamentos: cada conta numa linha, os meses do ano nas colunas e a situação por cor
(verde pago · amarelo vence logo · vermelho vencido sem pagar · claro a vencer · tracejado previsto)."""
import csv
import io
import re
from datetime import date
from urllib.parse import quote

from fastapi import Depends, Request
from fastapi.responses import HTMLResponse, Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from . import config, folha
from .auth import so_admin
from .db import get_db
from .financeiro import brl, somar_meses
from .main import _int, agora, app, render
from .models import ContaPagar, DespesaRecorrente, Funcionario, Usuario
from .seguranca import celula_csv

MESES_CURTOS = ["Jan", "Fev", "Mar", "Abr", "Mai", "Jun", "Jul", "Ago", "Set", "Out", "Nov", "Dez"]
FOLHA = ("Folha de pagamento", "Folha / pró-labore")
ORDEM = {"vencido": 0, "vence": 1, "aberto": 2, "previsto": 3, "pago": 4}


def _chave_avulsa(c) -> str:
    return re.sub(r"\s+", " ", (c.fornecedor or c.descricao or "Sem descrição").strip().lower())


def _sit_conta(c, hoje) -> str:
    if c.status == "pago":
        return "pago"
    dias = (c.vencimento - hoje).days
    if dias < 0:
        return "vencido"
    return "vence" if dias <= config.PAGAR_AVISO_DIAS else "aberto"


def montar(db, ano: int, hoje: date, categoria: str = "", so_abertos=False) -> dict:
    ini, fim = date(ano, 1, 1), date(ano, 12, 31)
    contas = db.scalars(select(ContaPagar).where(ContaPagar.vencimento >= ini, ContaPagar.vencimento <= fim,
                                                 ContaPagar.status != "cancelado")).all()
    recs = {d.id: d for d in db.scalars(select(DespesaRecorrente)).all()}
    linhas = {}

    def linha(chave, nome, sub, cat, grupo, link):
        return linhas.setdefault(chave, {"nome": nome, "sub": sub, "categoria": cat or "Outras", "grupo": grupo,
                                         "link": link, "meses": {}, "total": 0, "pago": 0})

    def pos(ln, mes, item):
        cel = ln["meses"].setdefault(mes, {"itens": [], "valor": 0, "sit": "pago", "dia": None, "link": None})
        cel["itens"].append(item)
        cel["valor"] += item["valor"]
        if len(cel["itens"]) == 1 or ORDEM[item["sit"]] < ORDEM[cel["sit"]]:     # a célula mostra a pior situação
            cel["sit"] = item["sit"]
        cel["dia"] = min(cel["dia"] or 99, item["dia"])
        cel["link"] = item["link"] if len(cel["itens"]) == 1 else ln["link"]
        ln["total"] += item["valor"]
        if item["sit"] == "pago":
            ln["pago"] += item["valor"]

    for c in contas:
        if c.despesa_id and c.despesa_id in recs:
            d = recs[c.despesa_id]
            ln = linha(("rec", d.id), d.fornecedor or d.descricao, d.descricao if d.fornecedor else "", d.categoria,
                       "Recorrentes", f"/financeiro/pagar/recorrentes?editar={d.id}#form")
        elif (c.categoria or "") in FOLHA:
            ln = linha(("folha", (c.fornecedor or "").lower()), c.fornecedor or "Folha", "",
                       "Folha de pagamento", "Folha", "/rh/folha")
        else:
            ln = linha(("av", _chave_avulsa(c)), c.fornecedor or c.descricao, "" if not c.fornecedor else "",
                       c.categoria, "Avulsas e parceladas", "/financeiro/pagar?situacao=todos&q=" + quote(c.fornecedor or c.descricao))
        v = c.valor_pago if c.status == "pago" and c.valor_pago is not None else c.valor
        pos(ln, c.vencimento.month, {"valor": v, "sit": _sit_conta(c, hoje), "dia": c.vencimento.day,
                                      "venc": c.vencimento, "desc": c.descricao + (f" ({c.parcela_fmt})" if not c.competencia else ""),
                                      "link": f"/financeiro/pagar?editar={c.id}#editar"})
    # recorrentes ainda não lançadas: previstas nos meses de vigência
    for d in recs.values():
        if not d.ativo:
            continue
        for m in range(1, 13):
            mi = date(ano, m, 1)
            mf = somar_meses(mi, 1)
            if d.inicio >= mf or (d.fim and d.fim < mi) or mf <= date(hoje.year, hoje.month, 1):
                continue                     # meses que já passaram sem lançamento não são projetados
            ln = linha(("rec", d.id), d.fornecedor or d.descricao, d.descricao if d.fornecedor else "", d.categoria,
                       "Recorrentes", f"/financeiro/pagar/recorrentes?editar={d.id}#form")
            if m in ln["meses"]:
                continue
            venc = somar_meses(mi, 0, d.dia_vencimento)
            pos(ln, m, {"valor": d.valor, "sit": "previsto", "dia": venc.day, "venc": venc,
                        "desc": f"{d.descricao} — prevista (ainda não lançada)", "link": ln["link"]})
    # salários a pagar ainda não pagos (os pagos já são contas da folha)
    atual = folha.competencia_de(hoje)
    for comp in {folha._mes_mais(atual, k) for k in (-1, 0, 1)}:
        for fu in db.scalars(select(Funcionario).where(Funcionario.ativo, Funcionario.salario > 0)).all():
            if not folha.na_competencia(fu, comp):
                continue
            venc = folha.dia_pagamento(fu, comp)
            if venc.year != ano:
                continue
            ln_f = folha.calcular(db, fu, comp, hoje)
            if ln_f["pago"] or ln_f["liquido"] <= 0:
                continue
            ln = linha(("folha", fu.nome.lower()), fu.nome, "", "Folha de pagamento", "Folha", "/rh/folha")
            dias = (venc - hoje).days
            pos(ln, venc.month, {"valor": ln_f["liquido"], "sit": "vencido" if dias < 0 else ("vence" if dias <= config.PAGAR_AVISO_DIAS else "aberto"),
                                 "dia": venc.day, "venc": venc, "desc": f"Salário de {folha.comp_rotulo(comp)} (líquido)",
                                 "link": f"/rh/folha?mes={comp}"})
    lista = list(linhas.values())
    if categoria:
        lista = [x for x in lista if x["categoria"] == categoria]
    if so_abertos:
        lista = [x for x in lista if any(c["sit"] != "pago" for c in x["meses"].values())]
    grupos = {}
    for x in sorted(lista, key=lambda x: (x["categoria"].lower(), x["nome"].lower())):
        grupos.setdefault(x["grupo"], []).append(x)
    ordem_g = ["Recorrentes", "Folha", "Avulsas e parceladas"]
    grupos = [(g, grupos[g]) for g in ordem_g if g in grupos]
    col = {m: {"total": 0, "pago": 0, "aberto": 0, "vencido": 0} for m in range(1, 13)}
    for x in lista:
        for m, c in x["meses"].items():
            col[m]["total"] += c["valor"]
            for it in c["itens"]:
                k = "pago" if it["sit"] == "pago" else ("vencido" if it["sit"] == "vencido" else "aberto")   # previsto conta como a pagar
                col[m][k] += it["valor"]
    cats = sorted({x["categoria"] for x in linhas.values()}, key=str.lower)
    return {"grupos": grupos, "col": col, "cats": cats, "linhas": lista,
            "tot": {k: sum(c[k] for c in col.values()) for k in ("total", "pago", "aberto", "vencido")}}


@app.get("/financeiro/planilha-pagamentos", response_class=HTMLResponse)
def planilha_pagamentos(request: Request, ano: str = "", categoria: str = "", abertos: str = "", csv_: str = "",
                        u: Usuario = Depends(so_admin), db: Session = Depends(get_db)):
    hoje = agora().date()
    a = _int(ano) or hoje.year
    a = a if 2000 <= a <= 2100 else hoje.year
    r = montar(db, a, hoje, categoria, bool(abertos))
    if request.query_params.get("csv"):
        buf = io.StringIO()
        w = csv.writer(buf, delimiter=";")
        w.writerow(["Grupo", "Conta", "Categoria"] + MESES_CURTOS + ["Total"])
        for g, xs in r["grupos"]:
            for x in xs:
                w.writerow([g, celula_csv(x["nome"]), celula_csv(x["categoria"])]
                           + [brl(x["meses"][m]["valor"]).replace("R$", "").strip() + f" ({x['meses'][m]['sit']})"
                              if m in x["meses"] else "" for m in range(1, 13)] + [brl(x["total"]).replace("R$", "").strip()])
        return Response("\ufeff" + buf.getvalue(), media_type="text/csv; charset=utf-8",
                        headers={"Content-Disposition": f'attachment; filename="pagamentos_{a}.csv"'})
    return render(request, "fin_planilha_pagamentos.html", u=u, r=r, ano=a, hoje=hoje, MESES_CURTOS=MESES_CURTOS,
                  f={"categoria": categoria, "abertos": bool(abertos)})
