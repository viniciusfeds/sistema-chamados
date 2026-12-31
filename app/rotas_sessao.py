"""Tempo de sessão: quanto falta e "continuar conectado"."""
from fastapi import Depends, Request
from fastapi.responses import JSONResponse

from . import auth
from .auth import checar_csrf, sessao_restante, usuario_atual
from .main import app
from .models import Usuario


@app.get("/sessao/estado")
def sessao_estado(request: Request, u: Usuario = Depends(usuario_atual)):
    return JSONResponse({"restante": sessao_restante(request)}, headers={"Cache-Control": "no-store"})


@app.post("/sessao/renovar", dependencies=[Depends(checar_csrf)])
def sessao_renovar(request: Request, u: Usuario = Depends(usuario_atual)):
    request.session["ua"] = int(auth.relogio())
    return JSONResponse({"restante": sessao_restante(request)}, headers={"Cache-Control": "no-store"})
