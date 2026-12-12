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


def pdf_recibo_folha(p, abatidos=()) -> bytes:
    fu = p.funcionario
    buf = BytesIO()
    doc = SimpleDocTemplate(buf, leftMargin=ML, rightMargin=MR, topMargin=16 * mm, bottomMargin=14 * mm,
                            title=f"Recibo de pagamento — {fu.nome}")
    titulo = (f"Recibo de salário — {p.competencia[5:]}/{p.competencia[:4]}" if p.tipo == "salario" and p.competencia
              else f"Recibo — {TIPOS_PAGAMENTO_RH[p.tipo]}")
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
