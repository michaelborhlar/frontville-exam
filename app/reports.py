"""Ranked result sheets as PDF and Word files."""
import io
import os
from datetime import datetime

BLUE = "#25398f"
FONTS = os.path.join(os.path.dirname(__file__), "fonts")
LEGEND = "Grades: A 70-100, B 60-69, C 50-59, D 45-49, E 40-44, F below 40."


def rank(rows: list[dict]) -> list[dict]:
    """Finished students only, highest to lowest. Equal percentages share a position (1, 2, 2, 4)."""
    done = [r for r in rows if r["status"] != "in_progress"]
    done.sort(key=lambda r: (-r["percent"], -r["score"], r["name"].lower()))
    out, last = [], None
    for i, r in enumerate(done, 1):
        if last is None or r["percent"] != last[0]:
            pos = i
        else:
            pos = last[1]
        last = (r["percent"], pos)
        out.append({**r, "position": pos})
    return out


def _remark(r) -> str:
    if r["pending_manual"]:
        return "Marking not complete"
    if r["status"] == "auto_submitted":
        return "Auto-submitted"
    if r["status"] == "timed_out":
        return "Time ran out"
    return "Make-up" if r["makeup"] else ""


def _n(x) -> str:
    return f"{x:g}"


def _meta(exam: dict, cls: str) -> str:
    bits = [exam["exam_type"]]
    if exam.get("subject"):
        bits.append(exam["subject"])
    if cls:
        bits.append(cls)
    bits.append(exam["start_label"])
    return "  |  ".join(bits)


def build_pdf(school: str, logo: bytes | None, exam: dict, rows: list[dict], cls: str, waiting: int) -> bytes:
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.units import mm
    from reportlab.lib.utils import ImageReader
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    from reportlab.platypus import Image, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

    if "DV" not in pdfmetrics.getRegisteredFontNames():
        pdfmetrics.registerFont(TTFont("DV", os.path.join(FONTS, "DejaVuSans.ttf")))
        pdfmetrics.registerFont(TTFont("DV-B", os.path.join(FONTS, "DejaVuSans-Bold.ttf")))
        pdfmetrics.registerFontFamily("DV", normal="DV", bold="DV-B", italic="DV", boldItalic="DV-B")
    blue = colors.HexColor(BLUE)
    h1 = ParagraphStyle("h1", fontName="DV-B", fontSize=17, textColor=blue, leading=21)
    h2 = ParagraphStyle("h2", fontName="DV-B", fontSize=12, leading=16)
    small = ParagraphStyle("sm", fontName="DV", fontSize=8.5, textColor=colors.HexColor("#4a5078"), leading=12)
    cell = ParagraphStyle("cell", fontName="DV", fontSize=9, leading=11.5)

    buf = io.BytesIO()

    def footer(canvas, doc):
        canvas.saveState()
        canvas.setFont("DV", 8)
        canvas.setFillColor(colors.HexColor("#6b7194"))
        canvas.drawString(15 * mm, 9 * mm, f"{school} - {exam['title']}")
        canvas.drawRightString(A4[0] - 15 * mm, 9 * mm, f"Page {doc.page}")
        canvas.restoreState()

    doc = SimpleDocTemplate(buf, pagesize=A4, leftMargin=15 * mm, rightMargin=15 * mm, topMargin=14 * mm,
                            bottomMargin=16 * mm, title=f"{exam['title']} - results", author=school)
    head_txt = [Paragraph(school, h1), Paragraph(f"{exam['title']} - result sheet", h2), Paragraph(_meta(exam, cls), small)]
    if logo:
        try:
            iw, ih = ImageReader(io.BytesIO(logo)).getSize()
            hgt = 20 * mm
            img = Image(io.BytesIO(logo), width=hgt * iw / ih, height=hgt)
            head = Table([[img, head_txt]], colWidths=[hgt * iw / ih + 5 * mm, None])
        except Exception:
            head = Table([[head_txt]])
    else:
        head = Table([[head_txt]])
    head.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "MIDDLE"), ("LEFTPADDING", (0, 0), (-1, -1), 0),
                              ("LINEBELOW", (0, 0), (-1, 0), 1.6, blue), ("BOTTOMPADDING", (0, 0), (-1, 0), 6)]))
    story = [head, Spacer(1, 5 * mm)]

    data = [["Pos.", "Name", "Class", "Score", "Out of", "%", "Grade", "Remark"]]
    for r in rows:
        data.append([str(r["position"]), Paragraph(r["name"], cell), r["class"], _n(r["score"]), _n(r["total"]),
                     f"{r['percent']:g}", r["grade"], Paragraph(_remark(r), cell)])
    if len(data) == 1:
        story.append(Paragraph("No finished results yet.", small))
    else:
        t = Table(data, repeatRows=1, colWidths=[12 * mm, 56 * mm, 18 * mm, 16 * mm, 16 * mm, 14 * mm, 14 * mm, 34 * mm])
        t.setStyle(TableStyle([
            ("FONTNAME", (0, 0), (-1, 0), "DV-B"), ("FONTNAME", (0, 1), (-1, -1), "DV"),
            ("FONTSIZE", (0, 0), (-1, -1), 9), ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#e4e9fa")),
            ("TEXTCOLOR", (0, 0), (-1, 0), blue), ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#c9cfe6")),
            ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f6f7fd")]),
            ("ALIGN", (3, 0), (6, -1), "RIGHT"), ("ALIGN", (0, 0), (0, -1), "CENTER"),
            ("VALIGN", (0, 0), (-1, -1), "MIDDLE"), ("TOPPADDING", (0, 0), (-1, -1), 4), ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
        ]))
        story.append(t)
    avg = sum(r["percent"] for r in rows) / len(rows) if rows else 0
    story += [Spacer(1, 4 * mm), Paragraph(LEGEND, small)]
    if rows:
        story.append(Paragraph(f"Students: {len(rows)}  |  Average: {avg:.1f}%  |  Highest: {rows[0]['percent']:g}%  |  "
                               f"Lowest: {rows[-1]['percent']:g}%", small))
    if waiting:
        story.append(Paragraph(f"{waiting} student(s) have not finished and are not listed.", small))
    story.append(Paragraph("Printed " + datetime.now().strftime("%d %b %Y"), small))
    doc.build(story, onFirstPage=footer, onLaterPages=footer)
    return buf.getvalue()


def build_docx(school: str, logo: bytes | None, exam: dict, rows: list[dict], cls: str, waiting: int) -> bytes:
    from docx import Document
    from docx.enum.table import WD_TABLE_ALIGNMENT
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    from docx.shared import Cm, Pt, RGBColor

    d = Document()
    sec = d.sections[0]
    sec.left_margin = sec.right_margin = Cm(1.8)
    sec.top_margin = sec.bottom_margin = Cm(1.6)
    st = d.styles["Normal"]
    st.font.name = "Calibri"
    st.font.size = Pt(10)
    blue = RGBColor(0x25, 0x39, 0x8F)

    if logo:
        try:
            p = d.add_paragraph()
            p.add_run().add_picture(io.BytesIO(logo), height=Cm(2.2))
        except Exception:
            pass
    p = d.add_paragraph()
    r = p.add_run(school)
    r.bold = True
    r.font.size = Pt(18)
    r.font.color.rgb = blue
    p.paragraph_format.space_after = Pt(0)
    p = d.add_paragraph()
    r = p.add_run(f"{exam['title']} - result sheet")
    r.bold = True
    r.font.size = Pt(13)
    p.paragraph_format.space_after = Pt(0)
    p = d.add_paragraph(_meta(exam, cls))
    p.runs[0].font.color.rgb = RGBColor(0x4A, 0x50, 0x78)

    def shade(c, color):
        tcPr = c._tc.get_or_add_tcPr()
        sh = OxmlElement("w:shd")
        sh.set(qn("w:val"), "clear")
        sh.set(qn("w:color"), "auto")
        sh.set(qn("w:fill"), color)
        tcPr.append(sh)

    heads = ["Pos.", "Name", "Class", "Score", "Out of", "%", "Grade", "Remark"]
    widths = [1.3, 5.4, 1.8, 1.6, 1.6, 1.5, 1.5, 3.2]
    t = d.add_table(rows=1, cols=len(heads))
    t.style = "Table Grid"
    t.alignment = WD_TABLE_ALIGNMENT.CENTER
    for i, h in enumerate(heads):
        c = t.rows[0].cells[i]
        c.text = ""
        run = c.paragraphs[0].add_run(h)
        run.bold = True
        run.font.color.rgb = blue
        shade(c, "E4E9FA")
    trPr = t.rows[0]._tr.get_or_add_trPr()
    th = OxmlElement("w:tblHeader")
    th.set(qn("w:val"), "true")
    trPr.append(th)  # repeat header row on every page
    for r_ in rows:
        vals = [str(r_["position"]), r_["name"], r_["class"], _n(r_["score"]), _n(r_["total"]),
                f"{r_['percent']:g}", r_["grade"], _remark(r_)]
        cells = t.add_row().cells
        for i, v in enumerate(vals):
            cells[i].text = v
            if i in (0, 3, 4, 5, 6):
                cells[i].paragraphs[0].alignment = WD_ALIGN_PARAGRAPH.RIGHT if i in (3, 4, 5) else WD_ALIGN_PARAGRAPH.CENTER
    t.autofit = False
    for i, w in enumerate(widths):
        t.columns[i].width = Cm(w)
    for row in t.rows:
        for i, w in enumerate(widths):
            row.cells[i].width = Cm(w)
    if not rows:
        d.add_paragraph("No finished results yet.")
    avg = sum(x["percent"] for x in rows) / len(rows) if rows else 0
    p = d.add_paragraph(LEGEND)
    p.paragraph_format.space_before = Pt(8)
    if rows:
        d.add_paragraph(f"Students: {len(rows)}   Average: {avg:.1f}%   Highest: {rows[0]['percent']:g}%   Lowest: {rows[-1]['percent']:g}%")
    if waiting:
        d.add_paragraph(f"{waiting} student(s) have not finished and are not listed.")
    out = io.BytesIO()
    d.save(out)
    return out.getvalue()
