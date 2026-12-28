"""Topologia de rede por unidade: quem está ligado em quem, situação de cada equipamento, mapa e controle de IPs.

O desenho é montado sozinho em árvore a partir do campo "conectado em" de cada equipamento. Um equipamento com
muitos filhos sem filhos próprios (switch com 16 câmeras) vira uma grade, para o mapa não ficar largo demais.
"""
import ipaddress
import math
from xml.sax.saxutils import escape

from .models import TIPOS_CONEXAO, TIPOS_EQUIPAMENTO

NW, NH = 168, 58          # tamanho do bloco do equipamento
GX, GY = 22, 56           # espaço entre irmãos / entre níveis
GY2 = 34                  # espaço entre linhas de uma grade
MAX_COL = 4               # acima disso, filhos-folha viram grade
MARGEM = 24

ROTULO_TIPO = {"facial": "FACIAL", "acesso": "ACESSO", "dvr": "DVR / NVR", "camera": "CÂMERA", "alarme": "ALARME",
               "roteador": "ROTEADOR", "switch": "SWITCH", "wifi": "ACCESS POINT", "totem": "TOTEM",
               "computador": "COMPUTADOR", "impressora": "IMPRESSORA", "audio": "ÁUDIO", "firewall": "FIREWALL",
               "link": "INTERNET", "rack": "RACK", "nobreak": "NOBREAK", "agente": "AGENTE NEXUS", "outro": "EQUIPAMENTO"}
COR_TIPO = {"link": "#1F5FA8", "firewall": "#6B4EA2", "roteador": "#1F5FA8", "switch": "#0F766E", "wifi": "#0F766E",
            "dvr": "#B45309", "camera": "#B45309", "facial": "#9A3412", "acesso": "#9A3412", "alarme": "#B3261E",
            "rack": "#4B5563", "nobreak": "#4B5563", "agente": "#F2560C"}
SITUACAO = {  # chave: (rótulo, cor)
    "online": ("Online", "#2E7D4F"),
    "offline": ("Offline", "#B3261E"),
    "afetado": ("Sem acesso (depende de equipamento offline)", "#D97706"),
    "sem": ("Não monitorado", "#9CA3AF"),
}


class ErroTopologia(Exception):
    pass


# ------------------------------------------------------------------ estrutura
def arvore(equipamentos):
    """Filhos de cada equipamento e as raízes (só ligações dentro da mesma lista)."""
    por_id = {e.id: e for e in equipamentos}
    filhos = {e.id: [] for e in equipamentos}
    raizes = []
    for e in equipamentos:
        pai = e.conectado_a_id
        if pai and pai in por_id and pai != e.id:
            filhos[pai].append(e)
        else:
            raizes.append(e)
    chave = lambda e: (list(TIPOS_EQUIPAMENTO).index(e.tipo) if e.tipo in TIPOS_EQUIPAMENTO else 99,
                       _porta_num(e.conectado_porta), e.nome.lower())
    for k in filhos:
        filhos[k].sort(key=chave)
    ordem_raiz = ["link", "firewall", "roteador", "switch"]
    raizes.sort(key=lambda e: (0 if filhos[e.id] else 1, ordem_raiz.index(e.tipo) if e.tipo in ordem_raiz else 9,
                               e.nome.lower()))
    return por_id, filhos, raizes


def _porta_num(p):
    dig = "".join(c for c in (p or "") if c.isdigit())
    return int(dig) if dig else 9999


def cria_ciclo(por_id: dict, eid: int, novo_pai: int | None) -> bool:
    """True se ligar `eid` em `novo_pai` fecharia um laço (A em B, B em A)."""
    atual, vistos = novo_pai, set()
    while atual:
        if atual == eid:
            return True
        if atual in vistos:
            return True
        vistos.add(atual)
        e = por_id.get(atual)
        atual = e.conectado_a_id if e else None
    return False


def situacoes(equipamentos) -> dict:
    """id -> (situacao, causa_id). Offline com algum ancestral offline vira 'afetado' (a causa é o ancestral)."""
    por_id, filhos, raizes = arvore(equipamentos)
    out = {}

    def andar(e, causa):
        if e.monitorar and e.monitor_status == "offline":
            st = ("afetado", causa) if causa else ("offline", None)
        elif causa and (not e.monitorar or e.monitor_status != "online"):
            st = ("afetado", causa)
        elif e.monitorar and e.monitor_status == "online":
            st = ("online", None)
        else:
            st = ("sem", None)
        out[e.id] = st
        nova = causa or (e.id if st[0] == "offline" else None)
        for f in filhos[e.id]:
            andar(f, nova)

    for r in raizes:
        andar(r, None)
    for e in equipamentos:             # o que sobrou (laço antigo no banco) entra sem causa
        out.setdefault(e.id, ("online", None) if e.monitorar and e.monitor_status == "online" else
                       ("offline", None) if e.monitorar and e.monitor_status == "offline" else ("sem", None))
    return out


# ------------------------------------------------------------------ layout
def layout(equipamentos):
    """Posições dos blocos e das linhas. Devolve dict(nos, linhas, largura, altura, soltos)."""
    por_id, filhos, raizes = arvore(equipamentos)
    ligados = [r for r in raizes if filhos[r.id]]
    soltos = [r for r in raizes if not filhos[r.id]]
    med = {}

    def grade(e):
        fs = filhos[e.id]
        return len(fs) > MAX_COL and all(not filhos[f.id] for f in fs)

    def medir(e):
        fs = filhos[e.id]
        if not fs:
            med[e.id] = (NW, NH)
        elif grade(e):
            cols, rows = MAX_COL, math.ceil(len(fs) / MAX_COL)
            med[e.id] = (max(NW, cols * NW + (cols - 1) * GX) + 14, NH + GY + rows * NH + (rows - 1) * GY2)
        else:
            for f in fs:
                medir(f)
            w = sum(med[f.id][0] for f in fs) + GX * (len(fs) - 1)
            med[e.id] = (max(NW, w), NH + GY + max(med[f.id][1] for f in fs))
        return med[e.id]

    nos, linhas = [], []

    def por(e, x, y):
        w, _ = med[e.id]
        cx = x + w / 2
        nos.append({"e": e, "x": cx - NW / 2, "y": y})
        fs = filhos[e.id]
        if not fs:
            return
        base = (cx, y + NH)
        if grade(e):
            gx0 = x + 14
            largura = MAX_COL * NW + (MAX_COL - 1) * GX
            gx0 += (w - 14 - largura) / 2
            tronco_x = gx0 - 10
            yb_prim = y + NH + GY / 2
            linhas.append({"pts": [base, (cx, yb_prim), (tronco_x, yb_prim)], "f": None})
            ultima = yb_prim
            for i, f in enumerate(fs):
                c, r = i % MAX_COL, i // MAX_COL
                fx, fy = gx0 + c * (NW + GX), y + NH + GY + r * (NH + GY2)
                nos.append({"e": f, "x": fx, "y": fy})
                yb = fy - (GY / 2 if r == 0 else GY2 / 2)
                ultima = max(ultima, yb)
                linhas.append({"pts": [(tronco_x, yb), (fx + NW / 2, yb), (fx + NW / 2, fy)], "f": f})
            linhas.append({"pts": [(tronco_x, yb_prim), (tronco_x, ultima)], "f": None})
            return
        xx = x + (w - (sum(med[f.id][0] for f in fs) + GX * (len(fs) - 1))) / 2
        ymeio = y + NH + GY / 2
        for f in fs:
            fw = med[f.id][0]
            fcx = xx + fw / 2
            linhas.append({"pts": [base, (cx, ymeio), (fcx, ymeio), (fcx, y + NH + GY)], "f": f})
            por(f, xx, y + NH + GY)
            xx += fw + GX

    x, altura = MARGEM, MARGEM
    for r in ligados:
        medir(r)
    # árvores lado a lado; se ficar largo demais, quebra em faixas
    LIM = 1500
    faixa_y, faixa_h, largura = MARGEM, 0, 0
    for r in ligados:
        w, h = med[r.id]
        if x > MARGEM and x + w > LIM:
            faixa_y += faixa_h + GY
            x, faixa_h = MARGEM, 0
        por(r, x, faixa_y)
        x += w + GX * 2
        faixa_h = max(faixa_h, h)
        largura = max(largura, x)
    altura = faixa_y + faixa_h if ligados else MARGEM
    # equipamentos sem ligação: grade separada embaixo
    soltos_y = None
    if soltos:
        soltos_y = altura + (GY if ligados else 0) + 26
        cols = max(1, min(len(soltos), int(max(largura, 4 * (NW + GX)) // (NW + GX))))
        for i, e in enumerate(soltos):
            c, r = i % cols, i // cols
            nos.append({"e": e, "x": MARGEM + c * (NW + GX), "y": soltos_y + r * (NH + GY2)})
        largura = max(largura, MARGEM + cols * (NW + GX))
        altura = soltos_y + math.ceil(len(soltos) / cols) * (NH + GY2)
    return {"nos": nos, "linhas": linhas, "largura": max(largura, NW + 2 * MARGEM) + MARGEM - GX,
            "altura": altura + MARGEM, "soltos_y": soltos_y, "n_ligados": len(equipamentos) - len(soltos)}


# ------------------------------------------------------------------ SVG (tela)
def _txt(v, n):
    v = (v or "").strip()
    return v if len(v) <= n else v[: n - 1] + "…"


def svg(equipamentos, link_base="/inventario/") -> str:
    if not equipamentos:
        return ""
    lay = layout(equipamentos)
    st = situacoes(equipamentos)
    W, H = lay["largura"], lay["altura"]
    p = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W:.0f} {H:.0f}" width="{W:.0f}" height="{H:.0f}" '
         'class="topo-svg" font-family="Lato, Carlito, Arial, sans-serif" role="img" aria-label="Topologia da rede">']
    for ln in sorted(lay["linhas"], key=lambda ln: st.get(ln["f"].id, ("sem",))[0] in ("offline", "afetado") if ln["f"] else False):
        f = ln["f"]
        sit = st.get(f.id, ("sem",))[0] if f else "sem"
        meio = (f.conexao_tipo or "cabo") if f else "cabo"
        cor = "#B3261E" if sit in ("offline", "afetado") else ("#F2560C" if meio == "fibra" else "#8A94A3")
        tr = ' stroke-dasharray="6 5"' if meio in ("wifi", "radio") else ""
        larg = 3 if meio == "fibra" else 1.8
        pts = " ".join(f"{a:.1f},{b:.1f}" for a, b in ln["pts"])
        p.append(f'<polyline points="{pts}" fill="none" stroke="{cor}" stroke-width="{larg}"{tr}/>')
        if f and f.conectado_porta:
            a, b = ln["pts"][-1]
            p.append(f'<text x="{a + 5:.1f}" y="{b - 6:.1f}" font-size="10.5" fill="#555">{escape(_txt(f.conectado_porta, 10))}</text>')
    if lay["soltos_y"] is not None:
        p.append(f'<text x="{MARGEM}" y="{lay["soltos_y"] - 10:.0f}" font-size="12" font-weight="700" fill="#555">'
                 'Sem ligação cadastrada</text>')
    for n in lay["nos"]:
        e, x, y = n["e"], n["x"], n["y"]
        sit, causa = st.get(e.id, ("sem", None))
        cor = SITUACAO[sit][1]
        tipo_cor = COR_TIPO.get(e.tipo, "#4B5563")
        dica = f"{e.nome} — {SITUACAO[sit][0]}" + (f" · IP {e.ip}" if e.ip else "") + (
            f" · porta {e.conectado_porta}" if e.conectado_porta else "")
        inativo = "" if e.ativo else ' opacity="0.5"'
        p.append(f'<a href="{link_base}{e.id}"{inativo}><title>{escape(dica)}</title>'
                 f'<rect x="{x:.1f}" y="{y:.1f}" width="{NW}" height="{NH}" rx="8" fill="#fff" stroke="{cor}" '
                 f'stroke-width="{2.2 if sit in ("offline", "afetado") else 1.3}"/>'
                 f'<rect x="{x:.1f}" y="{y:.1f}" width="6" height="{NH}" rx="3" fill="{cor}"/>'
                 f'<text x="{x + 14:.1f}" y="{y + 16:.1f}" font-size="9.5" font-weight="700" letter-spacing=".6" '
                 f'fill="{tipo_cor}">{escape(ROTULO_TIPO.get(e.tipo, "EQUIPAMENTO"))}</text>'
                 f'<text x="{x + 14:.1f}" y="{y + 33:.1f}" font-size="13" font-weight="700" fill="#1F2328">'
                 f'{escape(_txt(e.nome, 22))}</text>'
                 f'<text x="{x + 14:.1f}" y="{y + 49:.1f}" font-size="11" fill="#555">'
                 f'{escape(_txt(e.ip or e.marca_modelo or e.local or "", 26))}</text>'
                 f'<circle cx="{x + NW - 13:.1f}" cy="{y + 13:.1f}" r="5" fill="{cor}"/></a>')
    p.append("</svg>")
    return "".join(p)


# ------------------------------------------------------------------ IPs
def _ip(v):
    v = (v or "").strip()
    if not v:
        return None
    v = v.split("/")[0]
    if v.count(":") == 1:                     # 192.168.0.10:8080
        v = v.split(":")[0]
    try:
        return ipaddress.ip_address(v)
    except ValueError:
        return None


def validar_rede(cidr, gateway="", dhcp_inicio="", dhcp_fim=""):
    try:
        net = ipaddress.ip_network((cidr or "").strip(), strict=False)
    except ValueError:
        raise ErroTopologia("Faixa inválida. Use o formato 192.168.1.0/24.")
    if net.version == 4 and net.prefixlen < 16:
        raise ErroTopologia("Faixa grande demais (use /16 ou menor).")
    for rot, v in (("Gateway", gateway), ("Início do DHCP", dhcp_inicio), ("Fim do DHCP", dhcp_fim)):
        if (v or "").strip():
            a = _ip(v)
            if not a or a not in net:
                raise ErroTopologia(f"{rot} fora da faixa {net}.")
    a, b = _ip(dhcp_inicio), _ip(dhcp_fim)
    if (a and not b) or (b and not a):
        raise ErroTopologia("Informe o início e o fim do DHCP.")
    if a and b and a > b:
        raise ErroTopologia("O início do DHCP é maior que o fim.")
    return str(net)


def analisar_ips(equipamentos, redes) -> dict:
    """Uso de IPs por rede, conflitos, IPs fixos dentro do DHCP e IPs fora das redes cadastradas."""
    ativos = [e for e in equipamentos if e.ativo]
    usados = {}
    for e in ativos:
        a = _ip(e.ip)
        if a:
            usados.setdefault(a, []).append(e)
    conflitos = [(str(a), es) for a, es in sorted(usados.items()) if len(es) > 1]
    resumo, dentro = [], set()
    for r in redes:
        try:
            net = ipaddress.ip_network(r.cidr, strict=False)
        except ValueError:
            continue
        gw, ini, fim = _ip(r.gateway), _ip(r.dhcp_inicio), _ip(r.dhcp_fim)
        na_rede = sorted(a for a in usados if a in net)
        dentro.update(na_rede)
        no_dhcp = [(str(a), usados[a]) for a in na_rede if ini and fim and ini <= a <= fim]
        total = max(net.num_addresses - (2 if net.version == 4 and net.prefixlen <= 30 else 0), 0)
        ocupados = set(na_rede) | ({gw} if gw else set())
        dhcp_qtd = (int(fim) - int(ini) + 1) if ini and fim else 0
        livres = []
        if net.num_addresses <= 65536:
            for a in net.hosts():
                if a in ocupados or (ini and fim and ini <= a <= fim):
                    continue
                livres.append(str(a))
                if len(livres) >= 12:
                    break
        resumo.append({"rede": r, "net": str(net), "total": total, "usados": len(na_rede), "dhcp": dhcp_qtd,
                       "livres_qtd": max(total - len({a for a in ocupados if not (ini and fim and ini <= a <= fim)})
                                         - dhcp_qtd, 0),
                       "livres": livres, "no_dhcp": no_dhcp,
                       "lista": [(str(a), usados[a]) for a in na_rede], "gateway_ok": not gw or gw in usados})
    fora = [(str(a), es) for a, es in sorted(usados.items()) if redes and a not in dentro]
    invalidos = [e for e in ativos if (e.ip or "").strip() and not _ip(e.ip)]
    return {"redes": resumo, "conflitos": conflitos, "fora": fora, "invalidos": invalidos, "total_ips": len(usados)}


def proximo_livre(redes, equipamentos):
    a = analisar_ips(equipamentos, redes)
    for r in a["redes"]:
        if r["livres"]:
            return r["livres"][0]
    return None


def descricao_conexao(e) -> str:
    partes = []
    if e.conexao_tipo and e.conexao_tipo != "cabo":
        partes.append(TIPOS_CONEXAO.get(e.conexao_tipo, ""))
    if e.conectado_porta:
        partes.append(f"porta {e.conectado_porta}")
    return " · ".join(x for x in partes if x)
