from __future__ import annotations

import io
from pathlib import Path
from xml.sax.saxutils import escape

from jinja2 import Environment, FileSystemLoader, select_autoescape
from docx import Document
from docx.oxml.ns import qn
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.cidfonts import UnicodeCIDFont
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer

TEMPLATE_DIR = Path(__file__).parent / "templates"
_env = Environment(loader=FileSystemLoader(str(TEMPLATE_DIR)), autoescape=select_autoescape(default=False))


def render_markdown(data: dict) -> str:
    template = _env.get_template("report.md.j2")
    return template.render(**data)


_FONT = None


def _register_cjk_font() -> str:
    global _FONT
    if _FONT is None:
        try:
            pdfmetrics.registerFont(UnicodeCIDFont("STSong-Light"))
            _FONT = "STSong-Light"
        except Exception:
            _FONT = "Helvetica"
    return _FONT


def render_pdf(markdown_text: str) -> bytes:
    font = _register_cjk_font()
    buffer = io.BytesIO()
    doc = SimpleDocTemplate(buffer, pagesize=A4, leftMargin=18 * mm, rightMargin=18 * mm,
                            topMargin=16 * mm, bottomMargin=16 * mm)
    styles = getSampleStyleSheet()
    title_style = ParagraphStyle("DetectiveTitle", parent=styles["Title"], fontName=font, fontSize=18, leading=24)
    heading_style = ParagraphStyle("DetectiveHeading", parent=styles["Heading2"], fontName=font, fontSize=12, leading=17)
    body_style = ParagraphStyle("DetectiveBody", parent=styles["BodyText"], fontName=font, fontSize=8.5, leading=12)
    story = []
    for line in markdown_text.splitlines():
        raw = line.strip()
        if not raw:
            continue
        if raw.startswith("|"):
            cells = [escape(c.strip()) for c in raw.strip("|").split("|")]
            raw = " &nbsp;|&nbsp; ".join(cells)
        if raw.startswith("# "):
            story.append(Paragraph(escape(raw[2:]), title_style))
        elif raw.startswith("## "):
            story.append(Paragraph(escape(raw[3:]), heading_style))
        else:
            prefix = ""
            if raw.startswith("- "):
                prefix = "• "
                raw = raw[2:]
            elif raw.startswith("> "):
                prefix = ""
                raw = raw[2:]
            story.append(Paragraph(prefix + escape(raw), body_style))
        story.append(Spacer(1, 2))
    doc.build(story)
    return buffer.getvalue()


def render_docx(markdown_text: str) -> bytes:
    document = Document()
    normal = document.styles["Normal"]
    normal.font.name = "Microsoft YaHei"
    normal.font.size = None
    normal.element.rPr.rFonts.set(qn("w:eastAsia"), "Microsoft YaHei")
    for line in markdown_text.splitlines():
        raw = line.strip()
        if not raw:
            continue
        if raw.startswith("## "):
            document.add_heading(raw[3:], level=2)
        elif raw.startswith("# "):
            document.add_heading(raw[2:], level=1)
        else:
            paragraph = document.add_paragraph(raw)
            for run in paragraph.runs:
                run.font.name = "Microsoft YaHei"
                run._element.rPr.rFonts.set(qn("w:eastAsia"), "Microsoft YaHei")
    buffer = io.BytesIO()
    document.save(buffer)
    return buffer.getvalue()
