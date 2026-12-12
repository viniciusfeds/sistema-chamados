"""Pagamento das contas a pagar pelo Banco Inter (boleto pela linha digitável ou Pix copia e cola), sempre a pedido."""
import logging
import re
import uuid
from datetime import date, datetime, timezone

from . import config, inter

log = logging.getLogger("chamados.pagar_inter")


class ErroPagar(Exception):
    pass


def tipo_do_codigo(codigo: str):
    """'pix' (copia e cola), 'boleto' (linha digitável/código de barras) ou None."""
    c = (codigo or "").strip()
    if c.startswith("000201") and len(c) > 50:
        return "pix"
    d = re.sub(r"\D", "", c)
    if len(d) in (44, 47, 48) and not re.search(r"[A-Za-z@]", c):
        return "boleto"
    return None


def pode(c) -> bool:
    return bool(config.PAGAR_INTER and c.status == "aberto" and tipo_do_codigo(c.codigo_pagamento)
                and not aguardando(c))


def aguardando(c) -> bool:
    return c.status == "aberto" and bool(c.inter_idem) and (c.inter_status or "") not in ("FALHOU",)


def _agora():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _baixar(c, hoje: date, forma: str):
    c.status, c.pago_em, c.valor_pago, c.forma, c.inter_erro = "pago", hoje, c.valor, forma, None


def pagar(db, c, hoje: date):
    """Manda o pagamento ao Inter. Repetir (depois de falta de resposta) reaproveita a mesma idempotência."""
    if not config.PAGAR_INTER:
        raise ErroPagar("O pagamento pelo Inter está desligado (Configurações → Contas a pagar pelo Inter).")
    if not inter.configurado():
        raise ErroPagar("A integração com o Inter não está configurada (Administração → Integração bancária).")
    if c.status != "aberto":
        raise ErroPagar("Essa conta não está em aberto.")
    tipo = tipo_do_codigo(c.codigo_pagamento)
    if not tipo:
        raise ErroPagar("Informe na conta a linha digitável do boleto ou o Pix copia e cola.")
    if c.valor > round(config.PAGAR_INTER_LIMITE * 100):
        raise ErroPagar(f"O valor passa do limite por pagamento (R$ {config.PAGAR_INTER_LIMITE:,.2f}) — "
                        "Configurações → Contas a pagar pelo Inter.")
    if c.inter_codigo and aguardando(c):
        raise ErroPagar("Este pagamento já foi enviado ao Inter. Use “Consultar”.")
    novo = not c.inter_idem or (c.inter_status or "") == "FALHOU"
    if novo:
        c.inter_idem = str(uuid.uuid4())
    c.inter_tipo, c.inter_status, c.inter_em, c.inter_erro = tipo, "ENVIANDO", _agora(), None
    db.commit()                               # fica registrado ANTES de o dinheiro sair
    desc = f"{c.fornecedor or c.descricao}"
    try:
        if tipo == "pix":
            r = inter.pix_copia_cola(c.valor, c.codigo_pagamento.strip(), desc, c.inter_idem)
            c.inter_codigo = str(r.get("codigoSolicitacao") or "")[:60] or None
            st = str(r.get("tipoRetorno") or "").upper()
        else:
            r = inter.boleto_pagar(c.valor, re.sub(r"\D", "", c.codigo_pagamento), c.vencimento, c.inter_idem)
            c.inter_codigo = str(r.get("codigoTransacao") or "")[:60] or None
            st = str(r.get("statusPagamento") or "").upper()
            if int(r.get("quantidadeAprovadores") or 0) > 0 and "APROV" not in st:
                st = "AGUARDANDO_APROVACAO"
    except inter.PixIncerto as e:
        c.inter_status = "SEM_RESPOSTA"
        c.inter_erro = (f"{e} Não dá para saber se o pagamento saiu: confira o extrato do Inter. “Tentar de novo” é "
                        "seguro — o banco reconhece o mesmo pedido.")
        db.commit()
        return c
    except inter.ErroInter as e:
        c.inter_status, c.inter_erro = "FALHOU", str(e)
        db.commit()
        return c
    c.inter_status = st[:40] or "ENVIADO"
    if "APROV" in st and "APROVADO" not in st:
        c.inter_erro = "Pagamento criado: falta a sua aprovação no app/Internet Banking do Inter."
    elif "AGEND" in st:
        c.inter_erro = "O Inter agendou o pagamento" + (f" para {r.get('dataAgendamento')}" if r.get("dataAgendamento") else "") + "."
    elif st in ("PROCESSADO", "PAGO", "REALIZADO", "EFETIVADO", "APROVADO", "ENVIADO", "CONCLUIDO"):
        _baixar(c, hoje, "pix" if tipo == "pix" else "boleto")
        log.info("Conta %s paga pelo Inter (%s)", c.id, tipo)
    else:
        c.inter_erro = f"O Inter respondeu: {st or 'sem situação'}. Confira no extrato e confirme o pagamento aqui."
    db.commit()
    return c


def consultar(db, c, hoje: date):
    """Atualiza um pagamento que ficou esperando. Pix: consulta no Inter. Boleto: confira no extrato e dê a baixa."""
    if c.status != "aberto" or not c.inter_idem:
        return c
    if not c.inter_codigo:
        return pagar(db, c, hoje)
    if c.inter_tipo != "pix":
        c.inter_erro = ("O Inter não informa por aqui a situação de boleto já enviado. Confira no extrato do Inter e, "
                        "se foi pago, clique em Pagar → Confirmar pagamento.")
        db.commit()
        return c
    from .folha import PIX_FALHA, PIX_OK
    try:
        r = inter.pix_consultar(c.inter_codigo)
    except inter.ErroInter as e:
        c.inter_erro = f"Consulta ao Inter falhou: {e}"
        db.commit()
        return c
    st = r["status"].upper()
    c.inter_status = st[:40] or c.inter_status
    if any(k in st for k in PIX_FALHA):
        c.inter_status, c.inter_erro = "FALHOU", r["erro"] or f"O Inter informou: {st}."
    elif st in PIX_OK:
        _baixar(c, hoje, "pix")
    else:
        c.inter_erro = f"Situação no Inter: {st or 'sem informação'}."
    db.commit()
    return c
