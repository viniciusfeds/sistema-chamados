"""Despesas dos atendimentos (estacionamento, pedágio...): custo por chamado, reembolso a quem pagou e relatório."""
from datetime import date

from sqlalchemy import func, select

from .models import Chamado, DespesaChamado


def do_chamado(db, ch) -> list:
    return db.scalars(select(DespesaChamado).where(DespesaChamado.chamado_id == ch.id)
                      .order_by(DespesaChamado.data, DespesaChamado.id)).all()


def custo_por_chamado(db, ini: date, fim: date) -> dict:
    """{chamado_id: total em centavos} dos chamados abertos no período (para a rentabilidade)."""
    q = (select(DespesaChamado.chamado_id, func.sum(DespesaChamado.valor)).join(Chamado)
         .where(Chamado.abertura >= ini, Chamado.abertura <= fim).group_by(DespesaChamado.chamado_id))
    return {cid: v or 0 for cid, v in db.execute(q).all()}


def a_reembolsar(db) -> int:
    return db.scalar(select(func.count(DespesaChamado.id)).where(DespesaChamado.reembolsar.is_(True),
                                                                 DespesaChamado.reembolsado_em.is_(None))) or 0
