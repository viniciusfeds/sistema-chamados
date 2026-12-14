"""Recibo de pagamento do funcionário (salário com os adiantamentos descontados, ou pagamento avulso)."""
from io import BytesIO
from xml.sax.saxutils import escape

from reportlab.lib.units import mm
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from . import config
from .financeiro import brl
from .models import TIPOS_PAGAMENTO_RH
from .pdf import CINZA, LARG, LINHA, ML, MR, st
from .pdf_recibo import extenso

sTit = st("flT", fontName="Caladea-Bold", fontSize=17, leading=21)
sTxt = st("flX", fontSize=10.5, leading=15)
sPeq = st("flP", fontSize=8, leading=10, textColor=CINZA)
sDir = st("flD", fontSize=10.5, leading=15, alignment=2)
sAss = st("flA", fontSize=9.5, leading=12, alignment=1)


def _cpf(d):
    return f"{d[:3]}.{d[3:6]}.{d[6:9]}-{d[9:]}" if d and len(d) == 11 else (d or "")


def _hm(minutos) -> str:
    m = int(minutos or 0)
    sinal = "-" if m < 0 else ""
    m = abs(m)
    return f"{sinal}{m // 60}:{m % 60:02d}"


def _tabela(linhas, larguras, destaque_ultima=True):
    t = Table(linhas, colWidths=larguras)
    estilo = [("LINEBELOW", (0, 0), (-1, -2), .5, LINHA), ("TOPPADDING", (0, 0), (-1, -1), 3),
              ("BOTTOMPADDING", (0, 0), (-1, -1), 4), ("VALIGN", (0, 0), (-1, -1), "MIDDLE")]
    if destaque_ultima:
        estilo.append(("LINEABOVE", (0, -1), (-1, -1), 1, LINHA))
    t.setStyle(TableStyle(estilo))
    return t


def _holerite(p, abatidos, h, previa):
    """Demonstrativo do salário: proventos, descontos, jornada do mês e banco de horas."""
    fu = p.funcionario
    sCab = st("flC", fontSize=8, leading=10, textColor=CINZA, fontName="Carlito-Bold")
    el = [Paragraph(f"Holerite — {h['comp_rotulo']}" + (" <font size=10 color='#B07A00'>(prévia)</font>" if previa else ""), sTit),
          Paragraph(escape(f"{config.EMPRESA_RAZAO or config.EMPRESA_NOME}"
                           + (f" · CNPJ {config.EMPRESA_CNPJ}" if config.EMPRESA_CNPJ else "")), sPeq),
          Spacer(1, 4 * mm),
          Paragraph(f"<b>{escape(fu.nome)}</b>" + (f" · CPF {_cpf(fu.cpf)}" if fu.cpf else "")
                    + (f" · {escape(fu.cargo)}" if fu.cargo else "")
                    + (f" · admissão {fu.admissao:%d/%m/%Y}" if fu.admissao else ""), sTxt),
          Paragraph(escape(f"Competência {h['comp_rotulo']} · " + (f"pagamento previsto para {h['vencimento']:%d/%m/%Y}"
                                                                    if previa else f"pago em {p.data:%d/%m/%Y}")), sPeq),
          Spacer(1, 4 * mm)]
    W = [LARG * .52, LARG * .16, LARG * .16, LARG * .16]
    lin = [[Paragraph("DESCRIÇÃO", sCab), Paragraph("REFERÊNCIA", sCab), Paragraph("PROVENTOS", sCab),
            Paragraph("DESCONTOS", sCab)],
           [Paragraph("Salário", sTxt), Paragraph("mensal", sTxt), Paragraph(brl(h["salario"]), sDir), ""]]
    if h["he_min"]:
        lin.append([Paragraph(f"Horas extras do banco de horas (+{h['adicional']:g}%)", sTxt),
                    Paragraph(f"{_hm(h['he_min'])} h", sTxt), Paragraph(brl(h["he_valor"]), sDir), ""])
    for b in h.get("beneficios") or []:
        lin.append([Paragraph(escape(f"Benefício — {b['nome']}"), sTxt), Paragraph("mensal", sTxt),
                    Paragraph(brl(b["valor"]), sDir), ""])
    desc = 0
    for a in abatidos:
        lin.append([Paragraph(escape(f"Adiantamento de {a.data:%d/%m/%Y}" + (f" — {a.descricao}" if a.descricao else "")), sTxt),
                    "", "", Paragraph(brl(a.valor), sDir)])
        desc += a.valor
    bruto = h["salario"] + (h["he_valor"] or 0) + sum(b["valor"] for b in h.get("beneficios") or [])
    lin.append([Paragraph("<b>Totais</b>", sTxt), "", Paragraph(f"<b>{brl(bruto)}</b>", sDir),
                Paragraph(f"<b>{brl(desc)}</b>", sDir)])
    el += [_tabela(lin, W), Spacer(1, 2 * mm),
           _tabela([[Paragraph("<b>Valor líquido " + ("a receber" if previa else "pago") + "</b>", sTxt),
                     Paragraph(f"<b>{brl(p.valor)}</b>", sDir)]], [LARG * .68, LARG * .32], False)]
    hs = h.get("horas")
    if hs:
        el += [Spacer(1, 5 * mm), Paragraph("JORNADA DO MÊS", sCab), Spacer(1, 1 * mm),
               _tabela([[Paragraph(x, sPeq) for x in ("Horas previstas", "Trabalhadas", "Extras 50%", "Extras 100%",
                                                       "Atrasos/saídas", "Faltas")],
                        [Paragraph(x, sTxt) for x in (_hm(hs["previsto"]), _hm(hs["trabalhado"]), _hm(hs["extra50"]),
                                                       _hm(hs["extra100"]), _hm(hs["debito"]), str(hs["faltas"]))]],
                       [LARG / 6] * 6, False),
               Spacer(1, 4 * mm), Paragraph("BANCO DE HORAS", sCab), Spacer(1, 1 * mm)]
        bl = [[Paragraph("Saldo anterior", sTxt), Paragraph(_hm(hs["anterior"]), sDir)],
              [Paragraph("Saldo do mês (extras − atrasos)", sTxt), Paragraph(_hm(hs["saldo_mes"]), sDir)]]
        if hs["ajustes"]:
            bl.append([Paragraph("Ajustes lançados", sTxt), Paragraph(_hm(hs["ajustes"]), sDir)])
        pago_he = h["he_min"] or hs["he_pago"]
        if pago_he:
            bl.append([Paragraph("Horas pagas nesta folha", sTxt), Paragraph("-" + _hm(pago_he), sDir)])
        final = hs["final"] - (h["he_min"] if previa else 0)
        bl.append([Paragraph("<b>Saldo atual</b>", sTxt), Paragraph(f"<b>{_hm(final)}</b>", sDir)])
        el.append(_tabela(bl, [LARG * .68, LARG * .32]))
        if hs["proxima"] and not h["he_min"]:
            el.append(Paragraph(escape(f"O saldo positivo do banco de horas é pago na folha de "
                                       f"{hs['proxima'][5:]}/{hs['proxima'][:4]}."), sPeq))
    if h.get("entregues"):
        el += [Spacer(1, 4 * mm), Paragraph("BENEFÍCIOS DO MÊS ENTREGUES À PARTE", sCab),
               Paragraph(escape("; ".join(f"{n}" + (f" em {d:%d/%m/%Y}" if d else "") for n, d in h["entregues"])) + ".", sTxt)]
    el += [Spacer(1, 4 * mm),
           Paragraph("Demonstrativo do pagamento combinado. Encargos e descontos legais (INSS, FGTS, IRRF), quando houver, "
                     "não fazem parte deste documento.", sPeq)]
    if not previa:
        forma = "Pix pelo Banco Inter" if p.forma == "pix_inter" else "Pagamento registrado manualmente"
        el += [Spacer(1, 2 * mm),
               Paragraph(escape(f"Recebi a importância líquida de {brl(p.valor)} ({extenso(p.valor)}). {forma}"
                                + (f" · identificador {p.pix_e2e or p.pix_codigo}" if (p.pix_e2e or p.pix_codigo) else "")
                                + "."), sPeq),
               Spacer(1, 16 * mm), Table([[Paragraph("_" * 46 + f"<br/>{escape(fu.nome)}", sAss)]], colWidths=[LARG])]
    return el


def pdf_recibo_folha(p, abatidos=(), holerite=None, previa=False) -> bytes:
    fu = p.funcionario
    buf = BytesIO()
    doc = SimpleDocTemplate(buf, leftMargin=ML, rightMargin=MR, topMargin=16 * mm, bottomMargin=14 * mm,
                            title=f"{'Holerite' if holerite else 'Recibo de pagamento'} — {fu.nome}")
    if holerite:
        doc.build(_holerite(p, abatidos, holerite, previa))
        return buf.getvalue()
    titulo = f"Recibo — {TIPOS_PAGAMENTO_RH[p.tipo]}"
    el = [Paragraph(escape(titulo), sTit),
          Paragraph(escape(f"{config.EMPRESA_RAZAO or config.EMPRESA_NOME}"
                           + (f" · CNPJ {config.EMPRESA_CNPJ}" if config.EMPRESA_CNPJ else "")), sPeq),
          Spacer(1, 5 * mm),
          Paragraph(f"<b>{escape(fu.nome)}</b>" + (f" · CPF {_cpf(fu.cpf)}" if fu.cpf else "")
                    + (f" · {escape(fu.cargo)}" if fu.cargo else ""), sTxt), Spacer(1, 4 * mm)]
    linhas = []
    if p.tipo == "salario":
        linhas.append([Paragraph("Salário do mês", sTxt), Paragraph(brl(p.bruto or p.valor), sDir)])
        for a in abatidos:
            linhas.append([Paragraph(escape(f"(−) {TIPOS_PAGAMENTO_RH[a.tipo]} de {a.data:%d/%m/%Y}"
                                            + (f" — {a.descricao}" if a.descricao else "")), sTxt),
                           Paragraph("− " + brl(a.valor), sDir)])
    else:
        linhas.append([Paragraph(escape(TIPOS_PAGAMENTO_RH[p.tipo] + (f" — {p.descricao}" if p.descricao else "")), sTxt),
                       Paragraph(brl(p.valor), sDir)])
    linhas.append([Paragraph("<b>Valor pago</b>", sTxt), Paragraph(f"<b>{brl(p.valor)}</b>", sDir)])
    t = Table(linhas, colWidths=[LARG * .72, LARG * .28])
    t.setStyle(TableStyle([("LINEBELOW", (0, 0), (-1, -2), .5, LINHA), ("LINEABOVE", (0, -1), (-1, -1), 1, LINHA),
                           ("TOPPADDING", (0, 0), (-1, -1), 4), ("BOTTOMPADDING", (0, 0), (-1, -1), 5)]))
    forma = "Pix pelo Banco Inter" if p.forma == "pix_inter" else "Pagamento registrado manualmente"
    el += [t, Spacer(1, 5 * mm),
           Paragraph(escape(f"Recebi de {config.EMPRESA_RAZAO or config.EMPRESA_NOME} a importância de {brl(p.valor)} "
                            f"({extenso(p.valor)}), paga em {p.data:%d/%m/%Y}."), sTxt), Spacer(1, 2 * mm),
           Paragraph(escape(forma + (f" · chave {p.pix_chave}" if p.pix_chave else "")
                            + (f" · identificador {p.pix_e2e or p.pix_codigo}" if (p.pix_e2e or p.pix_codigo) else "")
                            + (f" · recebedor informado pelo banco: {p.pix_recebedor}" if p.pix_recebedor else "")), sPeq),
           Spacer(1, 18 * mm),
           Table([[Paragraph("_" * 46 + f"<br/>{escape(fu.nome)}", sAss)]], colWidths=[LARG])]
    doc.build(el)
    return buf.getvalue()
