"""Tela do assistente por voz e a rota que conversa com a IA."""
import json
import time

from fastapi import Depends, Form, Request
from fastapi.responses import HTMLResponse, JSONResponse
from sqlalchemy.orm import Session

from . import assistente, config
from .auth import checar_csrf, so_admin
from .db import get_db
from .main import app, render
from .models import Usuario

_uso = {}                      # usuário -> [instantes dos últimos pedidos] (limite de 30 por minuto)


@app.get("/assistente", response_class=HTMLResponse)
def assistente_tela(request: Request, u: Usuario = Depends(so_admin)):
    return render(request, "assistente.html", u=u, ligado=bool(config.IA_ASSISTENTE and config.IA_CHAVE))


@app.post("/assistente/mensagem", dependencies=[Depends(checar_csrf)])
def assistente_mensagem(texto: str = Form(""), historico: str = Form("[]"), u: Usuario = Depends(so_admin),
                        db: Session = Depends(get_db)):
    agora = time.time()
    fila = [t for t in _uso.get(u.id, []) if agora - t < 60]
    if len(fila) >= 30:
        return JSONResponse({"erro": "Muitos pedidos seguidos. Espere um minuto."}, 429)
    _uso[u.id] = fila + [agora]
    try:
        hist = json.loads(historico or "[]")
        hist = hist if isinstance(hist, list) else []
    except ValueError:
        hist = []
    try:
        return JSONResponse(assistente.conversar(db, u, texto, hist))
    except assistente.ErroAssistente as e:
        return JSONResponse({"erro": str(e)}, 400)
