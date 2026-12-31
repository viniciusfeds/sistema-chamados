"""Dashboard: os números da empresa numa página."""
from fastapi import Depends, Request
from fastapi.responses import HTMLResponse
from sqlalchemy.orm import Session

from . import dashboard as D
from .auth import so_equipe
from .db import get_db
from .main import _int, agora, app, clientes_ativos, render
from .models import Usuario


@app.get("/dashboard", response_class=HTMLResponse)
def dashboard(request: Request, periodo: str = "mes", cliente: str = "", u: Usuario = Depends(so_equipe),
              db: Session = Depends(get_db)):
    periodo = periodo if periodo in D.PERIODOS else "mes"
    cid = _int(cliente) or None
    hoje = agora().date()
    d = D.montar(db, u, hoje, periodo, cid)
    return render(request, "dashboard.html", u=u, d=d, periodos=D.PERIODOS, periodo=periodo, f_cliente=cid,
                  clientes=clientes_ativos(db), hoje=hoje)
