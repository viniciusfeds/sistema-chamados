"""Folha de pagamento simples: salário mensal menos os adiantamentos em aberto; transporte, refeição e outros
pagamentos ficam registrados sem descontar. O Pix sai pelo Banco Inter, sempre a pedido de um administrador."""
import logging
import re
import uuid
from datetime import date

from sqlalchemy import func, select

from . import config, inter
from .models import ContaPagar, Funcionario, PagamentoFuncionario

log = logging.getLogger("chamados.folha")
TIPOS_PIX = {"cpf": "CPF", "cnpj": "CNPJ", "telefone": "Celular", "email": "E-mail", "aleatoria": "Chave aleatória"}
ATIVOS = ("pago", "pendente")
# o que o Inter devolve na consulta do Pix
PIX_OK = ("PAGO", "PIX_PAGO", "PIX_ENVIADO", "ENVIADO", "EFETIVADO", "PROCESSADO", "APROVADO", "CONCLUIDO", "CONCLUÍDO")
PIX_FALHA = ("FALHA", "REJEIT", "ERRO", "CANCEL", "DEVOLV", "REPROV", "EXPIRAD", "NEGAD")


class ErroFolha(Exception):
    pass


# ------------------------------------------------------------------ chave Pix
def normalizar_chave(tipo: str, chave: str) -> str:
    c = (chave or "").strip()
    dig = re.sub(r"\D", "", c)
    if tipo == "cpf":
        if len(dig) != 11:
            raise ErroFolha("Chave Pix CPF precisa ter 11 números.")
        return dig
    if tipo == "cnpj":
        if len(dig) != 14:
            raise ErroFolha("Chave Pix CNPJ precisa ter 14 números.")
        return dig
    if tipo == "telefone":
        if dig.startswith("55") and len(dig) in (12, 13):
            dig = dig[2:]
        if len(dig) not in (10, 11):
            raise ErroFolha("Chave Pix celular: informe DDD + número.")
        return "+55" + dig
    if tipo == "email":
        if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", c):
            raise ErroFolha("Chave Pix e-mail inválida.")
        return c.lower()
    if tipo == "aleatoria":
        if not re.fullmatch(r"[0-9a-fA-F]{8}-(?:[0-9a-fA-F]{4}-){3}[0-9a-fA-F]{12}", c):
            raise ErroFolha("Chave aleatória inválida (formato xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx).")
        return c.lower()
    raise ErroFolha("Escolha o tipo da chave Pix.")


def chave_fmt(fu) -> str:
    return f"{TIPOS_PIX.get(fu.pix_tipo or '', '')} {fu.pix_chave}" if fu.pix_chave else ""


# ------------------------------------------------------------------ cálculo
def competencia_de(d: date) -> str:
    return d.strftime("%Y-%m")


def dia_pagamento(fu, comp: str) -> date:
    import calendar
    a, m = int(comp[:4]), int(comp[5:])
    return date(a, m, min(fu.dia_pagamento or 10, calendar.monthrange(a, m)[1]))


def adiantamentos_abertos(db, fu) -> list:
    return db.scalars(select(PagamentoFuncionario).where(
        PagamentoFuncionario.funcionario_id == fu.id, PagamentoFuncionario.desconta.is_(True),
        PagamentoFuncionario.status == "pago", PagamentoFuncionario.abatido_em_id.is_(None))
        .order_by(PagamentoFuncionario.data, PagamentoFuncionario.id)).all()


def salario_da_competencia(db, fu, comp: str):
    return db.scalar(select(PagamentoFuncionario).where(
        PagamentoFuncionario.funcionario_id == fu.id, PagamentoFuncionario.tipo == "salario",
        PagamentoFuncionario.competencia == comp, PagamentoFuncionario.status.in_(ATIVOS + ("falhou",)))
        .order_by(PagamentoFuncionario.id.desc()))


def calcular(db, fu, comp: str, hoje: date) -> dict:
    """Linha da folha: salário, adiantamentos a descontar (os mais antigos primeiro, até o valor do salário) e líquido."""
    bruto = fu.salario or 0
    descontar, fora, soma = [], [], 0
    for a in adiantamentos_abertos(db, fu):
        if soma + a.valor <= bruto:
            descontar.append(a)
            soma += a.valor
        else:
            fora.append(a)
    pago = salario_da_competencia(db, fu, comp)
    if pago and pago.status == "falhou":
        pago, falhou = None, pago
    else:
        falhou = None
    venc = dia_pagamento(fu, comp)
    return {"fu": fu, "comp": comp, "bruto": bruto, "descontar": descontar, "descontos": soma, "liquido": bruto - soma,
            "fora": fora, "pago": pago, "falhou": falhou, "vencimento": venc,
            "situacao": ("pago" if pago and pago.status == "pago" else "banco" if pago else
                         "sem_salario" if not bruto else "atrasado" if hoje > venc else "hoje" if hoje == venc else "aberto")}


def folha(db, comp: str, hoje: date) -> list:
    fus = db.scalars(select(Funcionario).where(Funcionario.ativo).order_by(Funcionario.nome)).all()
    return [calcular(db, fu, comp, hoje) for fu in fus]


def a_pagar_hoje(db, hoje: date) -> int:
    """Salários do mês com dia de pagamento chegado e ainda não pagos (contador do menu)."""
    return sum(1 for ln in folha(db, competencia_de(hoje), hoje) if ln["situacao"] in ("hoje", "atrasado"))


def resumo_mes(db, comp: str) -> dict:
    a, m = int(comp[:4]), int(comp[5:])
    ini, fim = date(a, m, 1), date(a + (m == 12), m % 12 + 1, 1)
    tot = {}
    for tipo, soma in db.execute(select(PagamentoFuncionario.tipo, func.sum(PagamentoFuncionario.valor)).where(
            PagamentoFuncionario.status == "pago", PagamentoFuncionario.data >= ini, PagamentoFuncionario.data < fim)
            .group_by(PagamentoFuncionario.tipo)).all():
        tot[tipo] = soma or 0
    tot["total"] = sum(tot.values())
    return tot


# ------------------------------------------------------------------ pagar
def _pix_do_dia(db, hoje: date) -> int:
    return db.scalar(select(func.sum(PagamentoFuncionario.valor)).where(
        PagamentoFuncionario.forma == "pix_inter", PagamentoFuncionario.status.in_(ATIVOS),
        PagamentoFuncionario.data == hoje)) or 0


def conferir_pix(db, fu, valor: int, hoje: date):
    if not config.FOLHA_PIX_INTER:
        raise ErroFolha("O Pix pelo Inter está desligado (Configurações → Folha de pagamento).")
    if not inter.configurado():
        raise ErroFolha("A integração com o Inter não está configurada (Administração → Integração bancária).")
    if not fu.pix_chave:
        raise ErroFolha(f"Cadastre a chave Pix de {fu.nome} em RH → Funcionários.")
    if valor > round(config.FOLHA_PIX_LIMITE * 100):
        raise ErroFolha(f"O valor passa do limite por Pix da folha (R$ {config.FOLHA_PIX_LIMITE:,.2f}). "
                        "Aumente o limite em Configurações → Folha de pagamento ou pague por fora e registre.")
    if _pix_do_dia(db, hoje) + valor > round(config.FOLHA_PIX_LIMITE_DIA * 100):
        raise ErroFolha("Este Pix passa do limite diário da folha (Configurações → Folha de pagamento).")


def _despesa(db, p, hoje: date):
    """Pagamento confirmado entra nas contas a pagar como despesa já paga."""
    if p.conta_pagar_id or p.status != "pago":
        return
    from .models import TIPOS_PAGAMENTO_RH
    c = ContaPagar(descricao=f"{TIPOS_PAGAMENTO_RH[p.tipo]} — {p.funcionario.nome}"[:200], fornecedor=p.funcionario.nome,
                   categoria="Folha de pagamento", valor=p.valor, vencimento=p.data, status="pago", pago_em=p.data,
                   valor_pago=p.valor, forma="pix", observacao=p.descricao, autor_id=p.autor_id)
    db.add(c)
    db.flush()
    p.conta_pagar_id = c.id


def _enviar_pix(db, p, hoje: date):
    """Manda o Pix do pagamento p. Nunca gera um segundo Pix: a idempotência é a do registro."""
    fu = p.funcionario
    rot = {"salario": f"Salario {p.competencia[5:]}/{p.competencia[:4]}" if p.competencia else "Salario",
           "adiantamento": "Adiantamento", "transporte": "Vale-transporte", "refeicao": "Refeicao"}.get(p.tipo, "Pagamento")
    try:
        r = inter.pix_enviar(p.valor, p.pix_chave, f"{rot} - {config.EMPRESA_NOME}", p.idempotencia)
    except inter.PixIncerto as e:
        p.status, p.erro = "pendente", (f"{e} Não dá para saber se o Pix saiu: confira o extrato do Inter. “Tentar de "
                                        "novo” é seguro — o banco reconhece o mesmo pedido e não paga duas vezes.")
        return
    except inter.ErroInter as e:
        p.status, p.erro = "falhou", str(e)
        return
    p.pix_codigo = str(r.get("codigoSolicitacao") or "")[:60] or None
    tipo = str(r.get("tipoRetorno") or "").upper()
    p.pix_status, p.erro = tipo[:40] or None, None
    if tipo == "APROVACAO":
        p.status, p.erro = "pendente", "O Pix foi criado e está esperando a sua aprovação no app/Internet Banking do Inter."
    elif tipo == "AGENDADO":
        p.status, p.erro = "pendente", "O Inter agendou o Pix (fora do horário ou do limite). Use “Consultar”."
    else:
        p.status = "pago"
        log.info("Pix da folha enviado: %s R$ %.2f para %s", p.tipo, p.valor / 100, fu.nome)


def _fechar(db, p, hoje: date):
    """Depois do envio/consulta: abate os adiantamentos (salário pago) ou solta de volta (falhou) e lança a despesa."""
    if p.tipo == "salario" and p.status in ("falhou", "cancelado"):
        for a in db.scalars(select(PagamentoFuncionario).where(PagamentoFuncionario.abatido_em_id == p.id)).all():
            a.abatido_em_id = None
    _despesa(db, p, hoje)


def lancar(db, fu, tipo: str, valor: int, hoje: date, *, data=None, descricao="", por_pix=False, autor_id=None):
    """Adiantamento, transporte, refeição ou outro. por_pix: paga agora pelo Inter; senão só registra (já pago)."""
    from .models import TIPOS_PAGAMENTO_RH
    if tipo not in TIPOS_PAGAMENTO_RH or tipo == "salario":
        raise ErroFolha("Tipo de pagamento inválido.")
    if valor <= 0:
        raise ErroFolha("Informe o valor.")
    if por_pix:
        conferir_pix(db, fu, valor, hoje)
    p = PagamentoFuncionario(funcionario_id=fu.id, funcionario=fu, tipo=tipo, data=hoje if por_pix else (data or hoje),
                             valor=valor, descricao=(descricao or "").strip()[:200] or None,
                             desconta=tipo == "adiantamento", forma="pix_inter" if por_pix else "manual",
                             status="pago", autor_id=autor_id)
    db.add(p)
    if por_pix:
        p.pix_chave, p.idempotencia, p.status = fu.pix_chave, str(uuid.uuid4()), "pendente"
        db.commit()                       # o registro existe ANTES de o dinheiro sair
        _enviar_pix(db, p, hoje)
    _fechar(db, p, hoje)
    db.commit()
    return p


def pagar_salario(db, fu, comp: str, hoje: date, *, por_pix=False, data=None, autor_id=None):
    ln = calcular(db, fu, comp, hoje)
    if ln["pago"]:
        raise ErroFolha(f"O salário de {fu.nome} de {comp[5:]}/{comp[:4]} já foi lançado.")
    if not ln["bruto"]:
        raise ErroFolha(f"Cadastre o salário de {fu.nome} em RH → Funcionários.")
    if ln["liquido"] <= 0:
        raise ErroFolha("Os adiantamentos já cobrem o salário: não há valor a pagar.")
    if por_pix:
        conferir_pix(db, fu, ln["liquido"], hoje)
    p = PagamentoFuncionario(funcionario_id=fu.id, funcionario=fu, tipo="salario", competencia=comp,
                             data=hoje if por_pix else (data or hoje), valor=ln["liquido"], bruto=ln["bruto"],
                             forma="pix_inter" if por_pix else "manual", status="pago", autor_id=autor_id,
                             descricao=f"Salário {comp[5:]}/{comp[:4]}")
    db.add(p)
    db.flush()
    for a in ln["descontar"]:
        a.abatido_em_id = p.id
    if por_pix:
        p.pix_chave, p.idempotencia, p.status = fu.pix_chave, str(uuid.uuid4()), "pendente"
        db.commit()
        _enviar_pix(db, p, hoje)
    _fechar(db, p, hoje)
    db.commit()
    return p


def consultar(db, p, hoje: date):
    """Atualiza um Pix que ficou aguardando (aprovação, agendamento ou resposta do banco)."""
    if p.forma != "pix_inter" or p.status != "pendente":
        return p
    if not p.pix_codigo:                    # não chegou resposta: repete o MESMO pedido (mesma idempotência)
        _enviar_pix(db, p, hoje)
    else:
        try:
            r = inter.pix_consultar(p.pix_codigo)
        except inter.ErroInter as e:
            p.erro = f"Consulta ao Inter falhou: {e}"
            db.commit()
            return p
        st = r["status"].upper()
        p.pix_status, p.pix_e2e = st[:40] or p.pix_status, r["e2e"][:40] or p.pix_e2e
        p.pix_recebedor = r["recebedor"][:160] or p.pix_recebedor
        if any(k in st for k in PIX_FALHA):
            p.status, p.erro = "falhou", r["erro"] or f"O Inter informou: {st}."
        elif st in PIX_OK:
            p.status, p.erro = "pago", None
        else:
            p.erro = f"Situação no Inter: {st or 'sem informação'}." + (f" {r['erro']}" if r["erro"] else "")
    _fechar(db, p, hoje)
    db.commit()
    return p


def cancelar(db, p, hoje: date):
    """Desfaz um lançamento manual ou um Pix que não saiu. Pix pago não se cancela (o dinheiro já foi)."""
    if p.forma == "pix_inter" and p.status in ATIVOS:
        raise ErroFolha("Este Pix já saiu (ou pode ter saído) pelo Inter: não dá para cancelar por aqui. Se foi "
                        "indevido, combine a devolução e lance como adiantamento.")
    if p.abatido_em_id:
        raise ErroFolha("Este adiantamento já foi descontado de um salário.")
    p.status = "cancelado"
    if p.conta_pagar_id:
        c = db.get(ContaPagar, p.conta_pagar_id)
        if c:
            db.delete(c)
        p.conta_pagar_id = None
    _fechar(db, p, hoje)
    db.commit()
