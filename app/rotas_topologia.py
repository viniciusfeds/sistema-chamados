"""Telas da topologia de rede por unidade."""
from fastapi import Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, Response
from sqlalchemy import func, select
from sqlalchemy.orm import Session, selectinload

from . import topologia as T
from .auth import checar_csrf, so_equipe
from .db import get_db
from .main import _int, agora, app, clientes_ativos, flash, render, tpl, voltar
from .models import TIPOS_CONEXAO, Cliente, Equipamento, RedeUnidade, Unidade, Usuario

tpl.env.globals.update(TIPOS_CONEXAO=TIPOS_CONEXAO, SITUACAO_TOPO=T.SITUACAO)


def so_topologia(u: Usuario = Depends(so_equipe)) -> Usuario:
    if not u.pode("inventario"):
        raise HTTPException(403, "Sem acesso ao inventário.")
    return u


def _unidade(db, uid) -> Unidade:
    un = db.get(Unidade, uid)
    if not un:
        raise HTTPException(404, "Unidade não encontrada.")
    return un


def _equips(db, uid, inativos=False):
    st = select(Equipamento).where(Equipamento.unidade_id == uid).order_by(Equipamento.nome)
    if not inativos:
        st = st.where(Equipamento.ativo)
    return db.scalars(st).all()


def _redes(db, uid):
    return db.scalars(select(RedeUnidade).where(RedeUnidade.unidade_id == uid).order_by(RedeUnidade.nome)).all()


@app.get("/topologia", response_class=HTMLResponse)
def topologia_lista(request: Request, cliente: str = "", u: Usuario = Depends(so_topologia), db: Session = Depends(get_db)):
    st = (select(Unidade).join(Cliente).where(Unidade.ativa).options(selectinload(Unidade.cliente))
          .order_by(Cliente.nome, Unidade.nome))
    if _int(cliente):
        st = st.where(Unidade.cliente_id == _int(cliente))
    unidades = db.scalars(st).all()
    eqs = db.scalars(select(Equipamento).where(Equipamento.ativo, Equipamento.unidade_id.in_([x.id for x in unidades]))).all()
    redes = dict(db.execute(select(RedeUnidade.unidade_id, func.count()).group_by(RedeUnidade.unidade_id)).all())
    resumo = {}
    for e in eqs:
        r = resumo.setdefault(e.unidade_id, {"total": 0, "ligados": 0, "offline": 0})
        r["total"] += 1
        r["ligados"] += 1 if e.conectado_a_id else 0
        r["offline"] += 1 if e.monitorar and e.monitor_status == "offline" else 0
    linhas = [(un, resumo.get(un.id, {"total": 0, "ligados": 0, "offline": 0}), redes.get(un.id, 0)) for un in unidades]
    linhas.sort(key=lambda x: (x[1]["total"] == 0, x[0].cliente.nome if x[0].cliente else "", x[0].nome))
    return render(request, "topologia_lista.html", u=u, linhas=linhas, clientes=clientes_ativos(db), f_cliente=_int(cliente))


@app.get("/topologia/{uid}", response_class=HTMLResponse)
def topologia_ver(request: Request, uid: int, u: Usuario = Depends(so_topologia), db: Session = Depends(get_db)):
    un = _unidade(db, uid)
    eqs = _equips(db, uid)
    redes = _redes(db, uid)
    sts = T.situacoes(eqs)
    por_id = {e.id: e for e in eqs}
    contagem = {k: sum(1 for v in sts.values() if v[0] == k) for k in T.SITUACAO}
    causas = [(e, [x for x in eqs if sts[x.id] == ("afetado", e.id)]) for e in eqs if sts[e.id][0] == "offline"]
    return render(request, "topologia.html", u=u, un=un, eqs=eqs, redes=redes, mapa=T.svg(eqs), sts=sts, por_id=por_id,
                  ips=T.analisar_ips(eqs, redes), contagem=contagem, causas=causas, n_ligados=sum(1 for e in eqs if e.conectado_a_id),
                  quando=agora())


@app.post("/topologia/{uid}/ligacoes", dependencies=[Depends(checar_csrf)])
async def topologia_ligacoes(request: Request, uid: int, u: Usuario = Depends(so_topologia), db: Session = Depends(get_db)):
    _unidade(db, uid)
    eqs = _equips(db, uid, inativos=True)
    por_id = {e.id: e for e in eqs}
    f = await request.form()
    mudou = 0
    for e in eqs:
        if f"pai_{e.id}" not in f:
            continue
        pai = _int(f.get(f"pai_{e.id}")) or None
        if pai and (pai not in por_id or pai == e.id):
            flash(request, f"Ligação inválida em {e.nome}.", "erro")
            db.rollback()
            return voltar(f"/topologia/{uid}#ligacoes")
        porta = (f.get(f"porta_{e.id}") or "").strip()[:30] or None
        meio = f.get(f"meio_{e.id}") or "cabo"
        meio = meio if meio in TIPOS_CONEXAO else "cabo"
        novo = (pai, porta if pai else None, meio if pai else None)
        if (e.conectado_a_id, e.conectado_porta, e.conexao_tipo) != novo:
            e.conectado_a_id, e.conectado_porta, e.conexao_tipo = novo
            mudou += 1
    for e in eqs:                                   # confere laços com tudo já aplicado
        if e.conectado_a_id and T.cria_ciclo(por_id, e.id, e.conectado_a_id):
            db.rollback()
            flash(request, f"Ligação em círculo: {e.nome} acabaria ligado nele mesmo. Confira quem está ligado em quem.", "erro")
            return voltar(f"/topologia/{uid}#ligacoes")
    db.commit()
    flash(request, f"{mudou} ligação(ões) atualizada(s)." if mudou else "Nada mudou.")
    return voltar(f"/topologia/{uid}")


@app.post("/topologia/{uid}/redes", dependencies=[Depends(checar_csrf)])
def topologia_rede_salvar(request: Request, uid: int, rid: str = Form(""), nome: str = Form(""), cidr: str = Form(""),
                          vlan: str = Form(""), gateway: str = Form(""), dhcp_inicio: str = Form(""),
                          dhcp_fim: str = Form(""), dns: str = Form(""), observacao: str = Form(""),
                          excluir: str = Form(""), u: Usuario = Depends(so_topologia), db: Session = Depends(get_db)):
    _unidade(db, uid)
    r = db.get(RedeUnidade, _int(rid)) if _int(rid) else None
    if r and r.unidade_id != uid:
        raise HTTPException(404)
    if r and excluir:
        db.delete(r)
        db.commit()
        flash(request, "Rede excluída.")
        return voltar(f"/topologia/{uid}#redes")
    try:
        net = T.validar_rede(cidr, gateway, dhcp_inicio, dhcp_fim)
    except T.ErroTopologia as e:
        flash(request, str(e), "erro")
        return voltar(f"/topologia/{uid}?rede={rid or 'nova'}#redes")
    r = r or RedeUnidade(unidade_id=uid)
    r.nome = (nome or "").strip()[:80] or net
    r.cidr = net
    r.vlan = vlan.strip()[:10] or None
    r.gateway, r.dhcp_inicio, r.dhcp_fim = gateway.strip() or None, dhcp_inicio.strip() or None, dhcp_fim.strip() or None
    r.dns, r.observacao = dns.strip()[:120] or None, observacao.strip()[:300] or None
    db.add(r)
    db.commit()
    flash(request, f"Rede {r.nome} salva.")
    return voltar(f"/topologia/{uid}#redes")


@app.get("/topologia/{uid}/pdf")
def topologia_pdf(uid: int, u: Usuario = Depends(so_topologia), db: Session = Depends(get_db)):
    from .pdf_topologia import pdf_topologia
    un = _unidade(db, uid)
    pdf = pdf_topologia(un, _equips(db, uid), _redes(db, uid), agora().strftime("%d/%m/%Y %H:%M"))
    import unicodedata
    nome = unicodedata.normalize("NFKD", un.nome).encode("ascii", "ignore").decode()
    nome = "".join(c if c.isalnum() else "_" for c in nome)[:40]
    return Response(pdf, media_type="application/pdf", headers={"Content-Disposition": f'inline; filename="Topologia_{nome}.pdf"'})
