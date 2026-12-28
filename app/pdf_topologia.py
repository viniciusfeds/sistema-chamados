"""PDF da topologia de rede de uma unidade (layout TecnosIT): mapa + equipamentos + redes."""
from io import BytesIO
from xml.sax.saxutils import escape

from reportlab.graphics.shapes import Circle, Drawing, Group, PolyLine, Rect, String
from reportlab.lib import colors
from reportlab.lib.units import mm
from reportlab.platypus import CondPageBreak, Paragraph, Spacer

from . import topologia as T
from .models import TIPOS_CONEXAO
from .pdf import H, LARG, _doc, _tabela_laranja, sCorpo, sSec, sSub, sTitulo, st

sCel = st("tc", fontSize=8.6, leading=10.5)
sCelB = st("tcb", fontName="Carlito-Bold", fontSize=8.6, leading=10.5)
sCab = st("tcab", fontName="Carlito-Bold", fontSize=8.6, leading=10.5, textColor=colors.white)


def _mapa(equipamentos, max_h):
    lay = T.layout(equipamentos)
    sts = T.situacoes(equipamentos)
    W, Hh = lay["largura"], lay["altura"]
    esc = min(LARG / W, max_h / Hh, 1.0)
    girar = False
    if W > Hh and esc < 0.45:                 # mapa largo: deitado numa página só, para ficar legível
        esc2 = min(max_h / W, LARG / Hh, 1.0)
        if esc2 > esc * 1.2:
            esc, girar = esc2, True
    d = Drawing(Hh * esc, W * esc) if girar else Drawing(W * esc, Hh * esc)
    g = Group()
    if girar:
        g.transform = (0, 1, -1, 0, Hh * esc, 0)
    d.add(g)
    y = lambda v: (Hh - v) * esc          # SVG cresce para baixo, o PDF para cima
    x = lambda v: v * esc
    for ln in sorted(lay["linhas"], key=lambda ln: sts.get(ln["f"].id, ("sem",))[0] in ("offline", "afetado") if ln["f"] else False):
        f = ln["f"]
        sit = sts.get(f.id, ("sem",))[0] if f else "sem"
        meio = (f.conexao_tipo or "cabo") if f else "cabo"
        cor = "#B3261E" if sit in ("offline", "afetado") else ("#F2560C" if meio == "fibra" else "#8A94A3")
        pts = []
        for a, b in ln["pts"]:
            pts += [x(a), y(b)]
        g.add(PolyLine(pts, strokeColor=colors.HexColor(cor), strokeWidth=(2.4 if meio == "fibra" else 1.2) * max(esc, .5),
                       strokeDashArray=[4, 3] if meio in ("wifi", "radio") else None))
        if f and f.conectado_porta:
            a, b = ln["pts"][-1]
            g.add(String(x(a + 5), y(b - 5), T._txt(f.conectado_porta, 10), fontName="Carlito",
                         fontSize=max(9 * esc, 4.5), fillColor=colors.HexColor("#555555")))
    if lay["soltos_y"] is not None:
        g.add(String(x(T.MARGEM), y(lay["soltos_y"] - 10), "Sem ligação cadastrada", fontName="Carlito-Bold",
                     fontSize=max(11 * esc, 5), fillColor=colors.HexColor("#555555")))
    for n in lay["nos"]:
        e, nx, ny = n["e"], n["x"], n["y"]
        sit = sts.get(e.id, ("sem", None))[0]
        cor = colors.HexColor(T.SITUACAO[sit][1])
        g.add(Rect(x(nx), y(ny + T.NH), T.NW * esc, T.NH * esc, rx=6 * esc, ry=6 * esc, fillColor=colors.white,
                   strokeColor=cor, strokeWidth=(1.8 if sit in ("offline", "afetado") else 1) * max(esc, .5)))
        g.add(Rect(x(nx), y(ny + T.NH), 5 * esc, T.NH * esc, fillColor=cor, strokeColor=None))
        g.add(Circle(x(nx + T.NW - 13), y(ny + 13), 4.5 * esc, fillColor=cor, strokeColor=None))
        g.add(String(x(nx + 14), y(ny + 16), T.ROTULO_TIPO.get(e.tipo, "EQUIPAMENTO"), fontName="Carlito-Bold",
                     fontSize=8.5 * esc, fillColor=colors.HexColor(T.COR_TIPO.get(e.tipo, "#4B5563"))))
        g.add(String(x(nx + 14), y(ny + 33), T._txt(e.nome, 24), fontName="Carlito-Bold", fontSize=12.5 * esc,
                     fillColor=colors.HexColor("#1F2328")))
        g.add(String(x(nx + 14), y(ny + 49), T._txt(e.ip or e.marca_modelo or e.local or "", 28), fontName="Carlito",
                     fontSize=10.5 * esc, fillColor=colors.HexColor("#555555")))
    return d, girar


def pdf_topologia(unidade, equipamentos, redes, quando: str) -> bytes:
    buf = BytesIO()
    doc = _doc(buf, f"Topologia de rede — {unidade.nome}")
    sts = T.situacoes(equipamentos)
    por_id = {e.id: e for e in equipamentos}
    E = [Paragraph("TOPOLOGIA DE REDE", sTitulo), Spacer(1, 4),
         Paragraph(escape(f"{unidade.cliente.nome if unidade.cliente else ''} — {unidade.nome}"), sSub), Spacer(1, 6),
         Paragraph(escape(f"Situação em {quando}. {len(equipamentos)} equipamento(s); legenda: verde online, vermelho "
                          "offline, laranja sem acesso por depender de um equipamento offline, cinza não monitorado. "
                          "Linha laranja = fibra; tracejada = Wi-Fi/rádio."), sCorpo), Spacer(1, 8)]
    if equipamentos:
        mapa, girar = _mapa(equipamentos, H - 66 * mm - 70)
        if girar:
            from reportlab.platypus import PageBreak
            E += [Paragraph("O mapa está deitado na próxima página: gire a folha para ler.", sCorpo), PageBreak(), mapa,
                  PageBreak()]
        else:
            E += [mapa, Spacer(1, 10)]
    E += [CondPageBreak(60), Paragraph("EQUIPAMENTOS", sSec), Spacer(1, 4)]
    linhas = [[Paragraph(c, sCab) for c in ("Equipamento", "Tipo", "IP / MAC", "Ligado em", "Situação")]]
    for e in sorted(equipamentos, key=lambda e: (e.tipo, e.nome.lower())):
        pai = por_id.get(e.conectado_a_id)
        lig = (pai.nome if pai else "—") + (f" · porta {e.conectado_porta}" if e.conectado_porta else "") + (
            f" · {TIPOS_CONEXAO.get(e.conexao_tipo, '')}" if e.conexao_tipo and e.conexao_tipo != "cabo" else "")
        sit = sts.get(e.id, ("sem",))[0]
        linhas.append([Paragraph(escape(e.nome) + (f"<br/><font color='#777777'>{escape(e.local)}</font>" if e.local else ""), sCelB),
                       Paragraph(escape(e.tipo_rotulo), sCel),
                       Paragraph(escape(e.ip or "—") + (f"<br/><font color='#777777'>{escape(e.mac)}</font>" if e.mac else ""), sCel),
                       Paragraph(escape(lig), sCel),
                       Paragraph(f"<font color='{T.SITUACAO[sit][1]}'>{escape(T.SITUACAO[sit][0].split(' (')[0])}</font>", sCelB)])
    E.append(_tabela_laranja(linhas, [LARG * .26, LARG * .16, LARG * .2, LARG * .24, LARG * .14]))
    if redes:
        a = T.analisar_ips(equipamentos, redes)
        E += [Spacer(1, 10), CondPageBreak(60), Paragraph("REDES E ENDEREÇAMENTO", sSec), Spacer(1, 4)]
        linhas = [[Paragraph(c, sCab) for c in ("Rede", "Faixa / VLAN", "Gateway", "DHCP", "IPs em uso")]]
        for r in a["redes"]:
            rd = r["rede"]
            linhas.append([Paragraph(escape(rd.nome), sCelB),
                           Paragraph(escape(r["net"]) + (f" · VLAN {escape(rd.vlan)}" if rd.vlan else ""), sCel),
                           Paragraph(escape(rd.gateway or "—"), sCel),
                           Paragraph(escape(f"{rd.dhcp_inicio} a {rd.dhcp_fim}" if rd.dhcp_inicio else "—"), sCel),
                           Paragraph(f"{r['usados']} de {r['total']}", sCel)])
        E.append(_tabela_laranja(linhas, [LARG * .22, LARG * .24, LARG * .16, LARG * .24, LARG * .14]))
        if a["conflitos"]:
            E += [Spacer(1, 6), Paragraph("<b>Atenção — IP repetido:</b> " + escape("; ".join(
                f"{ip} ({', '.join(e.nome for e in es)})" for ip, es in a["conflitos"])), sCorpo)]
    doc.build(E)
    return buf.getvalue()
