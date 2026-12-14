"""Benefícios dos funcionários: quem tem direito no mês (pelas regras e pelo ponto), entrega e pagamento.

Atraso: com o horário de entrada cadastrado no funcionário, é o dia em que a primeira marcação passou da entrada +
tolerância. Sem horário de entrada, é o dia em que trabalhou menos que a jornada (além da tolerância), sem contar
faltas."""
from datetime import datetime, timedelta

from sqlalchemy import select

from .models import BeneficioConcessao, BeneficioRH, Funcionario


class ErroBeneficio(Exception):
    pass


def contar(db, fu, comp: str, hoje) -> dict:
    """Atrasos e faltas do funcionário no mês, pelo ponto."""
    from . import ponto
    ini, fim = ponto.mes_ini_fim(comp)
    dias, tot = ponto.periodo(db, fu, ini, fim, hoje)
    atrasos = []
    for d in dias:
        if not d["passado"] or not d["previsto"] or d["falta"] or not d["marcacoes"]:
            continue
        if fu.hora_entrada:
            limite = (datetime.combine(d["data"], fu.hora_entrada) + timedelta(minutes=fu.tolerancia_min or 0)).time()
            if d["marcacoes"][0].momento.time() > limite:
                atrasos.append(d["data"])
        elif d["debito"] > 0:
            atrasos.append(d["data"])
    return {"atrasos": len(atrasos), "dias_atraso": atrasos, "faltas": tot["faltas"], "fechado": fim < hoje,
            "criterio": "entrada" if fu.hora_entrada else "jornada"}


def elegiveis(db, b: BeneficioRH, comp: str) -> list:
    from .folha import na_competencia
    fus = db.scalars(select(Funcionario).where(Funcionario.ativo).order_by(Funcionario.nome)).all()
    ids = set(b.funcionarios or [])
    return [f for f in fus if (not ids or f.id in ids) and na_competencia(f, comp)]


def concessao(db, b, fu, comp, criar=False):
    c = db.scalar(select(BeneficioConcessao).where(BeneficioConcessao.beneficio_id == b.id,
                                                   BeneficioConcessao.funcionario_id == fu.id,
                                                   BeneficioConcessao.competencia == comp))
    if not c and criar:
        c = BeneficioConcessao(beneficio_id=b.id, funcionario_id=fu.id, competencia=comp, beneficio=b, funcionario=fu,
                               status="pendente")
        db.add(c)
    return c


def avaliar(db, b: BeneficioRH, fu, comp: str, hoje) -> dict:
    cont = contar(db, fu, comp, hoje)
    motivos = []
    if b.max_atrasos and cont["atrasos"] >= b.max_atrasos:
        motivos.append(f"{cont['atrasos']} atraso(s) — o limite é menos de {b.max_atrasos}")
    if b.max_faltas and cont["faltas"] >= b.max_faltas:
        motivos.append(f"{cont['faltas']} falta(s) — o limite é menos de {b.max_faltas}")
    pela_regra = not motivos
    c = concessao(db, b, fu, comp)
    direito = pela_regra
    if c and c.decisao == "conceder":
        direito = True
    elif c and c.decisao == "negar":
        direito = False
    return {"beneficio": b, "fu": fu, "comp": comp, **cont, "pela_regra": pela_regra, "motivos": motivos,
            "direito": direito, "concessao": c, "status": c.status if c else "pendente",
            "manual": bool(c and c.decisao)}


def apuracao(db, comp: str, hoje) -> list:
    out = []
    for b in db.scalars(select(BeneficioRH).where(BeneficioRH.ativo).order_by(BeneficioRH.nome)).all():
        out.append((b, [avaliar(db, b, fu, comp, hoje) for fu in elegiveis(db, b, comp)]))
    return out


def da_folha(db, fu, comp: str, hoje) -> list:
    """Benefícios em dinheiro que entram junto com o salário da competência: [{id, nome, valor}]."""
    out = []
    for b in db.scalars(select(BeneficioRH).where(BeneficioRH.ativo, BeneficioRH.forma == "folha",
                                                  BeneficioRH.valor > 0)).all():
        if fu not in elegiveis(db, b, comp):
            continue
        a = avaliar(db, b, fu, comp, hoje)
        if a["direito"]:
            out.append({"id": b.id, "nome": b.nome, "valor": b.valor})
    return out


def decidir(db, b, fu, comp, decisao: str, motivo: str, autor_id=None):
    c = concessao(db, b, fu, comp, criar=True)
    if c.status in ("entregue", "pago", "na_folha"):
        raise ErroBeneficio("Este benefício já foi entregue/pago neste mês.")
    c.decisao = decisao if decisao in ("conceder", "negar") else None
    c.motivo = (motivo or "").strip()[:200] or None
    c.autor_id = autor_id
    db.commit()
    return c


def entregar(db, b, fu, comp, quando, autor_id=None):
    a = avaliar(db, b, fu, comp, quando)
    if not a["direito"]:
        raise ErroBeneficio(f"{fu.nome} não tem direito a {b.nome} em {comp[5:]}/{comp[:4]}. Para dar mesmo assim, "
                            "use “Conceder mesmo assim”.")
    c = concessao(db, b, fu, comp, criar=True)
    if c.status != "pendente":
        raise ErroBeneficio("Já foi entregue/pago neste mês.")
    c.status, c.entregue_em, c.autor_id = "entregue", quando, autor_id
    if b.valor:                                       # custo da cesta entra nas despesas
        from .models import ContaPagar
        db.add(ContaPagar(descricao=f"{b.nome} — {fu.nome} ({comp[5:]}/{comp[:4]})"[:200], fornecedor=fu.nome,
                          categoria="Folha de pagamento", valor=b.valor, vencimento=quando, status="pago",
                          pago_em=quando, valor_pago=b.valor, autor_id=autor_id))
    db.commit()
    return c


def pagar(db, b, fu, comp, hoje, *, por_pix=False, autor_id=None):
    """Benefício em dinheiro pago à parte: registra (ou manda Pix) como pagamento da folha do tipo Benefício."""
    from . import folha
    a = avaliar(db, b, fu, comp, hoje)
    if not a["direito"]:
        raise ErroBeneficio(f"{fu.nome} não tem direito a {b.nome} neste mês.")
    c = concessao(db, b, fu, comp, criar=True)
    if c.status != "pendente":
        raise ErroBeneficio("Já foi entregue/pago neste mês.")
    if not b.valor:
        raise ErroBeneficio("Informe o valor do benefício no cadastro.")
    db.flush()
    try:
        p = folha.lancar(db, fu, "beneficio", b.valor, hoje, descricao=f"{b.nome} {comp[5:]}/{comp[:4]}",
                         por_pix=por_pix, autor_id=autor_id)
    except folha.ErroFolha as e:
        db.rollback()
        raise ErroBeneficio(str(e))
    c = concessao(db, b, fu, comp, criar=True)
    c.pagamento_id = p.id
    c.status = "pago" if p.status in ("pago", "pendente") else "pendente"
    c.entregue_em = hoje if c.status == "pago" else None
    db.commit()
    return c, p


def desfazer(db, c):
    if c.status == "na_folha":
        raise ErroBeneficio("Este benefício foi pago junto com o salário: cancele o salário na folha.")
    if c.pagamento_id and c.status == "pago":
        raise ErroBeneficio("Foi pago em dinheiro: cancele o pagamento na folha.")
    c.status, c.entregue_em = "pendente", None
    db.commit()
