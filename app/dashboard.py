"""Dashboard: os números da empresa numa página. Cada bloco é calculado à parte; se um falhar, os outros aparecem."""
import logging
from datetime import date, timedelta

from sqlalchemy import func, or_, select
from sqlalchemy.orm import selectinload

from . import config
from .models import (Chamado, ClienteFiscal, Compra, Contrato, ContaPagar, Equipamento, ItemCatalogo, NotaProduto,
                     NotaRecebida, NotaServico, PagamentoFuncionario, SolicitacaoCompra, Titulo, Unidade, Usuario)

log = logging.getLogger("nexus.dashboard")

PERIODOS = {"hoje": "Hoje", "mes": "Este mês", "90": "90 dias", "ano": "Ano"}
MESES = ["Jan", "Fev", "Mar", "Abr", "Mai", "Jun", "Jul", "Ago", "Set", "Out", "Nov", "Dez"]


def intervalo(periodo: str, hoje: date):
    """(início, fim, início do período anterior, fim do anterior, rótulo da comparação)."""
    if periodo == "hoje":
        return hoje, hoje, hoje - timedelta(days=7), hoje - timedelta(days=7), "mesmo dia da semana passada"
    if periodo == "90":
        ini = hoje - timedelta(days=89)
        return ini, hoje, ini - timedelta(days=90), ini - timedelta(days=1), "90 dias anteriores"
    if periodo == "ano":
        ini = date(hoje.year, 1, 1)
        ant = date(hoje.year - 1, 1, 1)
        return ini, hoje, ant, _mesmo_dia(ant.year, hoje), "mesmo período do ano passado"
    ini = date(hoje.year, hoje.month, 1)
    am = (hoje.month - 2) % 12 + 1
    ay = hoje.year - (hoje.month == 1)
    return ini, hoje, date(ay, am, 1), _mesmo_dia(ay, hoje, am), "mesmo período do mês passado"


def _mesmo_dia(ano, hoje, mes=None):
    mes = mes or hoje.month
    for d in range(hoje.day, 0, -1):
        try:
            return date(ano, mes, d)
        except ValueError:
            continue
    return date(ano, mes, 1)


def _bloco(nome):
    def deco(fn):
        def run(*a, **k):
            try:
                return fn(*a, **k)
            except Exception:  # noqa: BLE001
                log.exception("Dashboard: falha no bloco %s", nome)
                return {"erro": True}
        return run
    return deco


def _fiscais_do_cliente(db, cliente_id):
    if not cliente_id:
        return None
    return [x for x in db.scalars(select(ClienteFiscal.id).where(ClienteFiscal.cliente_id == cliente_id)).all()]


def _variacao(atual, anterior):
    if not anterior:
        return None
    return round(100 * (atual - anterior) / anterior)


# ------------------------------------------------------------------ atenção
@_bloco("atencao")
def atencao(db, u, hoje, cliente_id=None, chamados=None, sla_av=None):
    out = {}
    eq = select(Equipamento).join(Unidade).where(Equipamento.ativo, Equipamento.monitorar,
                                                 Equipamento.monitor_status == "offline")
    if cliente_id:
        eq = eq.where(Unidade.cliente_id == cliente_id)
    off = db.scalars(eq).all()
    out["offline"] = len(off)
    out["offline_unidades"] = len({e.unidade_id for e in off})
    estourados = [c for c in (chamados or []) if sla_av and c.id in sla_av and sla_av[c.id]["estourado"]
                  and not c.sla_solucao_em]
    out["sla"] = len(estourados)
    if estourados:
        mais = min(estourados, key=lambda c: c.criado_em or hoje)
        out["sla_mais_antigo"] = (hoje - (mais.abertura or hoje)).days
    if u.papel == "admin":
        st = select(Titulo).where(Titulo.status == "aberto", Titulo.vencimento < hoje)
        fis = _fiscais_do_cliente(db, cliente_id)
        if fis is not None:
            st = st.where(Titulo.cliente_fiscal_id.in_(fis or [0]))
        venc = db.scalars(st).all()
        out["vencidos"], out["vencidos_valor"] = len(venc), sum(t.valor for t in venc)
        from . import folha, pagar_inter
        compras = db.scalar(select(func.count()).select_from(SolicitacaoCompra)
                            .where(SolicitacaoCompra.status == "solicitada")) or 0
        pix = len(folha.agendados(db))
        banco = sum(1 for c in db.scalars(select(ContaPagar).where(ContaPagar.status == "aberto",
                                                                    ContaPagar.inter_idem.isnot(None))).all()
                    if pagar_inter.aguardando(c))
        out["aprovar"] = {"compras": compras, "pix": pix, "banco": banco, "total": compras + pix + banco}
    return out


# ------------------------------------------------------------------ financeiro
def _recebido(db, ini, fim, fis=None):
    st = select(Titulo).where(Titulo.status == "pago", Titulo.pago_em >= ini, Titulo.pago_em <= fim)
    if fis is not None:
        st = st.where(Titulo.cliente_fiscal_id.in_(fis or [0]))
    return sum((t.valor_pago or t.valor) for t in db.scalars(st).all())


def _saidas_previstas(db, hoje, ate):
    """Contas a pagar, recorrentes ainda não lançadas e folha até `ate` (o que a agenda de pagamentos mostra)."""
    from .rotas_agenda_pagamentos import eventos_do_mes
    evs, ini = [], date(hoje.year, hoje.month, 1)
    while ini <= ate:
        fim = date(ini.year + (ini.month == 12), ini.month % 12 + 1, 1) - timedelta(days=1)
        evs += eventos_do_mes(db, ini, fim, hoje)
        ini = fim + timedelta(days=1)
    vistos, out = set(), []
    for e in evs:
        if e["lado"] != "saida" or e["situacao"] == "pago" or e["data"] > ate:
            continue
        chave = (e["data"], e["titulo"], e["valor"], e["origem"])
        if chave not in vistos:
            vistos.add(chave)
            out.append(e)
    out.sort(key=lambda e: (e["data"], -e["valor"]))
    return out


@_bloco("financeiro")
def financeiro(db, hoje, periodo, cliente_id=None):
    ini, fim, aini, afim, comp = intervalo(periodo, hoje)
    fis = _fiscais_do_cliente(db, cliente_id)
    fat = _recebido(db, ini, fim, fis)
    ant = _recebido(db, aini, afim, fis)
    ate = hoje + timedelta(days=30)
    st = select(Titulo).where(Titulo.status == "aberto", Titulo.vencimento <= ate)
    if fis is not None:
        st = st.where(Titulo.cliente_fiscal_id.in_(fis or [0]))
    rec = db.scalars(st).all()
    saidas = _saidas_previstas(db, hoje, ate)
    a_pagar = sum(e["valor"] for e in saidas)
    contratos = db.scalars(select(Contrato).where(Contrato.ativo)).all()
    if fis is not None:
        contratos = [c for c in contratos if c.cliente_fiscal_id in fis]
    a_receber = sum(t.valor for t in rec)
    folha_no_periodo = any(e["origem"] == "Folha" for e in saidas)
    return {"faturamento": fat, "anterior": ant, "variacao": _variacao(fat, ant), "comparacao": comp,
            "a_receber": a_receber, "receber_qtd": len(rec), "receber_vencidos": sum(1 for t in rec if t.vencimento < hoje),
            "a_pagar": a_pagar, "pagar_qtd": len(saidas), "folha_incluida": folha_no_periodo,
            "saldo": a_receber - a_pagar, "recorrente": sum(c.valor for c in contratos), "contratos": len(contratos),
            "saidas": saidas}


@_bloco("fluxo")
def fluxo(db, hoje, meses=6, cliente_id=None):
    fis = _fiscais_do_cliente(db, cliente_id)
    out = []
    for i in range(meses - 1, -1, -1):
        m = (hoje.month - 1 - i) % 12 + 1
        a = hoje.year + (hoje.month - 1 - i) // 12
        ini = date(a, m, 1)
        fim = date(a + (m == 12), m % 12 + 1, 1) - timedelta(days=1)
        ent = _recebido(db, ini, fim, fis)
        sai = 0
        if fis is None:
            sai = sum((c.valor_pago or c.valor) for c in db.scalars(select(ContaPagar).where(
                ContaPagar.status == "pago", ContaPagar.pago_em >= ini, ContaPagar.pago_em <= fim)).all())
        out.append({"mes": MESES[m - 1], "entradas": ent, "saidas": sai})
    topo = max([1] + [x["entradas"] for x in out] + [x["saidas"] for x in out])
    escala = _escala(topo)
    for x in out:
        x["h_ent"] = round(150 * x["entradas"] / escala)
        x["h_sai"] = round(150 * x["saidas"] / escala)
    return {"meses": out, "escala": escala, "marcas": [escala, escala * 2 // 3, escala // 3],
            "so_entradas": fis is not None, "vazio": topo <= 1}


def _escala(v):
    """Topo 'redondo' do gráfico, divisível por 3 (para as três linhas de guia)."""
    import math
    reais = v / 100
    if reais <= 300:
        return 30000
    p = 10 ** int(math.log10(reais))
    for m in (1.5, 3, 6, 9, 12, 15, 30, 60, 90):
        if reais <= m * p:
            return int(m * p * 100)
    return int(reais * 100)


# ------------------------------------------------------------------ chamados
def chamados_base(db, u, cliente_id=None):
    from .main import _filtrar
    return [c for c in _filtrar(db, u, cliente_id) if not c.cancelado]


@_bloco("chamados")
def chamados(db, u, hoje, periodo, lista, sla_av):
    from . import regras, sla
    ini, fim, *_ = intervalo(periodo, hoje)
    sts = {c.id: regras.status_geral(c) for c in lista}
    abertos = [c for c in lista if sts[c.id] not in ("concluido", "cancelado")]
    no_periodo = [c for c in lista if c.abertura and ini <= c.abertura <= fim]
    ind = sla.indicadores(no_periodo)["geral"] if no_periodo else None
    sol = ind["solucao"] if ind else {"pct": None, "medio": None}
    mes_ini = date(hoje.year, hoje.month, 1)
    prev = [c for c in lista if (c.origem or "") == "preventiva" and c.abertura and c.abertura >= mes_ini]
    tecnicos = {}
    for c in lista:
        if not c.tecnico_id:
            continue
        t = tecnicos.setdefault(c.tecnico_id, {"fechados": 0, "abertos": 0})
        if sts[c.id] == "concluido" and c.abertura and ini <= c.abertura <= fim:
            t["fechados"] += 1
        elif sts[c.id] not in ("concluido", "cancelado"):
            t["abertos"] += 1
    nomes = {x.id: x.nome for x in db.scalars(select(Usuario).where(Usuario.id.in_(list(tecnicos) or [0]))).all()}
    por_tec = sorted(({"nome": nomes.get(k, "—"), **v} for k, v in tecnicos.items() if v["fechados"] or v["abertos"]),
                     key=lambda x: (-x["fechados"], -x["abertos"]))[:6]
    maior = max([1] + [x["fechados"] + x["abertos"] for x in por_tec])
    for x in por_tec:
        x["pct"] = round(100 * x["fechados"] / maior)
        x["pct_ab"] = round(100 * x["abertos"] / maior)
    return {"abertos": len(abertos), "aprovacao": sum(1 for c in abertos if sts[c.id] == "aprovacao"),
            "pendentes": sum(1 for c in abertos if sts[c.id] == "pendente"),
            "sla_pct": sol["pct"], "sla_base": sol.get("base", 0) if ind else 0,
            "tempo_medio": sla.fmt_min(sol["medio"]) if sol["medio"] is not None else None,
            "satisfacao": ind["satisfacao"]["media"] if ind else None,
            "respostas": ind["satisfacao"]["respostas"] if ind else 0,
            "prev_total": len(prev), "prev_feitas": sum(1 for c in prev if sts[c.id] == "concluido"),
            "abertos_periodo": len(no_periodo), "por_tecnico": por_tec,
            "meta_solucao": None}


# ------------------------------------------------------------------ clientes e contratos
@_bloco("rentabilidade")
def rentabilidade(db, hoje):
    from . import contratos_gestao as cg
    from .despesas_chamado import custo_por_chamado as desp
    from .estoque import custo_por_chamado as pecas
    ini = date(hoje.year, hoje.month, 1)
    r = cg.rentabilidade(db, ini, hoje, pecas(db, ini, hoje), desp(db, ini, hoje))
    linhas = r["linhas"] if isinstance(r, dict) and "linhas" in r else r
    com_receita = [x for x in linhas if x["contrato"] or x["avulso"]]
    melhores = sorted([x for x in com_receita if x["resultado"] + x["avulso"] > 0],
                      key=lambda x: -(x["resultado"] + x["avulso"]))[:3]
    piores = [x for x in sorted(linhas, key=lambda x: x["resultado"]) if x["resultado"] < 0][:2]
    return {"melhores": melhores, "piores": [p for p in piores if p not in melhores]}


@_bloco("contratos")
def contratos(db, hoje):
    from . import contratos_gestao as cg
    ativos = db.scalars(select(Contrato).where(Contrato.ativo)).all()
    reajuste = cg.pendentes(db, hoje)
    vencendo = [c for c in ativos if c.fim and hoje <= c.fim <= hoje + timedelta(days=60)]
    cancelados = db.scalar(select(func.count()).select_from(Contrato).where(
        Contrato.ativo.is_(False), Contrato.fim >= date(hoje.year, 1, 1))) or 0
    return {"ativos": len(ativos), "reajuste": len(reajuste), "vencendo": len(vencendo), "cancelados": cancelados}


# ------------------------------------------------------------------ operação
@_bloco("monitoramento")
def monitoramento(db, cliente_id=None):
    st = select(Equipamento).join(Unidade).where(Equipamento.ativo, Equipamento.monitorar)
    if cliente_id:
        st = st.where(Unidade.cliente_id == cliente_id)
    eqs = db.scalars(st).all()
    on = sum(1 for e in eqs if e.monitor_status == "online")
    off = [e for e in eqs if e.monitor_status == "offline"]
    total = len(eqs)
    pct = round(100 * on / total) if total else None
    return {"total": total, "online": on, "offline": len(off), "unidades_off": len({e.unidade_id for e in off}),
            "pct": pct, "arco": pct or 0}


@_bloco("compras")
def compras(db):
    a_aprovar = db.scalar(select(func.count()).select_from(SolicitacaoCompra)
                          .where(SolicitacaoCompra.status == "solicitada")) or 0
    receber = db.scalar(select(func.count()).select_from(Compra).where(Compra.status.in_(("comprada", "parcial")))) or 0
    notas = db.scalar(select(func.count()).select_from(NotaRecebida).where(
        NotaRecebida.status.in_(("resumo", "completa")), NotaRecebida.situacao == "autorizada")) or 0
    baixo = db.scalar(select(func.count()).select_from(ItemCatalogo).where(
        ItemCatalogo.ativo, ItemCatalogo.estoque_minimo > 0,
        or_(ItemCatalogo.estoque.is_(None), ItemCatalogo.estoque < ItemCatalogo.estoque_minimo))) or 0
    return {"aprovar": a_aprovar, "receber": receber, "notas": notas, "baixo": baixo}


@_bloco("fiscal")
def fiscal(db, hoje):
    ini = date(hoje.year, hoje.month, 1)
    nfse = db.scalars(select(NotaServico).where(NotaServico.status == "autorizada", NotaServico.ambiente == "producao",
                                                NotaServico.competencia >= ini)).all()
    nfe = db.scalars(select(NotaProduto).where(NotaProduto.status == "autorizada", NotaProduto.ambiente == "producao",
                                               NotaProduto.autorizada_em >= ini)).all()
    rej = (db.scalar(select(func.count()).select_from(NotaServico).where(NotaServico.status == "rejeitada")) or 0) + \
          (db.scalar(select(func.count()).select_from(NotaProduto).where(NotaProduto.status == "rejeitada")) or 0)
    total = sum(n.valor for n in nfse) + sum(n.valor_total for n in nfe)
    aliq = float(getattr(config, "DASH_ALIQUOTA_SIMPLES", 0) or 0)
    return {"nfse_qtd": len(nfse), "nfse_valor": sum(n.valor for n in nfse), "nfe_qtd": len(nfe),
            "nfe_valor": sum(n.valor_total for n in nfe), "rejeitadas": rej, "total": total,
            "imposto": round(total * aliq / 100) if aliq else None, "aliquota": aliq}


@_bloco("rh")
def rh(db, hoje):
    from . import beneficios, folha
    comp = folha.competencia_padrao(db, hoje)
    linhas = folha.folha(db, comp, hoje)
    liquido = sum(max(x.get("liquido") or 0, 0) for x in linhas)
    pagos = sum(1 for x in linhas if x.get("pago"))
    resumo = folha.resumo_mes(db, folha.competencia_de(hoje))
    ag = folha.agendados(db)
    bens = []
    for b, avs in beneficios.apuracao(db, folha.competencia_de(hoje), hoje)[:2]:
        bens.append({"nome": b.nome, "direito": sum(1 for a in avs if a["direito"]), "total": len(avs)})
    return {"comp": folha.comp_rotulo(comp), "liquido": liquido, "pessoas": len(linhas), "pagos": pagos,
            "adiantamentos": resumo.get("adiantamento", 0), "agendados": len(ag), "agendados_valor": sum(p.valor for p in ag),
            "beneficios": bens}


# ------------------------------------------------------------------ tudo
def montar(db, u, hoje, periodo="mes", cliente_id=None) -> dict:
    from . import sla
    admin = u.papel == "admin"
    lista = chamados_base(db, u, cliente_id)
    from . import regras
    abertos = [c for c in lista if regras.status_geral(c) not in ("concluido", "cancelado")]
    sla_av = {}
    for c in abertos:
        if sla.conta(c):
            try:
                sla_av[c.id] = sla.avaliar(c)
            except Exception:  # noqa: BLE001
                pass
    d = {"periodo": periodo, "admin": admin,
         "atencao": atencao(db, u, hoje, cliente_id, abertos, sla_av),
         "chamados": chamados(db, u, hoje, periodo, lista, sla_av),
         "monitoramento": monitoramento(db, cliente_id)}
    if admin:
        d.update({"financeiro": financeiro(db, hoje, periodo, cliente_id), "fluxo": fluxo(db, hoje, 6, cliente_id),
                  "rentabilidade": rentabilidade(db, hoje), "contratos": contratos(db, hoje), "compras": compras(db),
                  "fiscal": fiscal(db, hoje), "rh": rh(db, hoje)})
    elif u.pode("inventario"):
        d["compras"] = compras(db)
    return d
