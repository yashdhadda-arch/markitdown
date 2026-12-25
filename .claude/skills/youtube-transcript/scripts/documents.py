"""Write the finished transcript as Markdown, Word or PDF.

``doc`` is {"title": str, "details": [str], "body": [(clock or None, text)]}.
"""

import re
from pathlib import Path

FONTS = Path(__file__).parents[1] / "fonts"
FORMATS = ("md", "docx", "pdf")
UNSAFE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")


def write_md(doc, target):
    lines = [f"# {doc['title']}", "", *(f"- {d}" for d in doc["details"])]
    for at, text in doc["body"]:
        lines += ["", f"**[{at}]** {text}" if at else text]
    target.write_text("\n".join(lines) + "\n", "utf-8")


def write_docx(doc, target):
    from docx import Document
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    from docx.shared import Cm, Pt, RGBColor

    word = Document()
    section = word.sections[0]
    section.page_width, section.page_height = Cm(21), Cm(29.7)
    section.left_margin = section.right_margin = Cm(2.5)
    section.top_margin = section.bottom_margin = Cm(2.5)
    normal = word.styles["Normal"]
    normal.font.name, normal.font.size = "Calibri", Pt(11)
    normal.paragraph_format.space_after = Pt(9)
    normal.paragraph_format.line_spacing = 1.2
    word.core_properties.title = doc["title"][:255]
    word.core_properties.author = ""
    word.add_heading(doc["title"], level=1)
    grey = RGBColor(0x59, 0x59, 0x59)
    for detail in doc["details"]:
        line = word.add_paragraph()
        line.paragraph_format.space_after = Pt(1)
        run = line.add_run(detail)
        run.font.size, run.font.color.rgb = Pt(9.5), grey
    first = True
    for at, text in doc["body"]:
        line = word.add_paragraph()
        if first and doc["details"]:
            line.paragraph_format.space_before = Pt(12)
        first = False
        if at:
            run = line.add_run(f"[{at}] ")
            run.bold, run.font.color.rgb = True, grey
        line.add_run(text)
    footer = section.footer.paragraphs[0]
    footer.alignment = WD_ALIGN_PARAGRAPH.CENTER
    field = OxmlElement("w:fldSimple")
    field.set(qn("w:instr"), "PAGE")
    footer._p.append(field)
    word.save(str(target))


def write_pdf(doc, target):
    from fpdf import FPDF

    class Page(FPDF):
        def footer(self):
            self.set_y(-15)
            self.set_font("Noto", size=9)
            self.set_text_color(89)
            self.cell(0, 8, str(self.page_no()), align="C")

    pdf = Page(format="A4")
    pdf.set_margins(25, 22, 25)
    pdf.set_auto_page_break(True, margin=22)
    pdf.add_font("Noto", "", FONTS / "NotoSans-Regular.ttf")
    pdf.add_font("Noto", "B", FONTS / "NotoSans-Bold.ttf")
    pdf.add_font("Devanagari", "", FONTS / "NotoSansDevanagari-Regular.ttf")
    # The Hindi font has no bold, so a Hindi word in the title is not bold.
    pdf.set_fallback_fonts(["Devanagari"], exact_match=False)
    pdf.set_text_shaping(True)
    pdf.set_title(doc["title"])
    pdf.add_page()

    def block(text, size, height, after, style="", colour=0):
        pdf.set_font("Noto", style, size)
        pdf.set_text_color(colour)
        pdf.multi_cell(0, height, text, align="L", new_x="LMARGIN", new_y="NEXT")
        pdf.ln(after)

    block(doc["title"], 16, 8, 3, "B")
    for detail in doc["details"]:
        block(detail, 9, 5, 0, colour=89)
    pdf.ln(5)
    for at, text in doc["body"]:
        block(f"[{at}] {text}" if at else text, 10.5, 6, 3)
    pdf.output(str(target))


def unprintable(doc):
    """Characters that the bundled PDF fonts cannot show."""
    from fontTools.ttLib import TTFont

    known = set()
    for name in ("NotoSans-Regular", "NotoSansDevanagari-Regular"):
        known |= set(TTFont(FONTS / f"{name}.ttf").getBestCmap())
    text = doc["title"] + "".join(doc["details"]) + "".join(t for _, t in doc["body"])
    return sorted({c for c in text if ord(c) not in known and not c.isspace()})


def write(doc, target, kind):
    clean = lambda text: UNSAFE.sub("", text)
    doc = {
        "title": clean(doc["title"]),
        "details": [clean(d) for d in doc["details"]],
        "body": [(at, clean(text)) for at, text in doc["body"]],
    }
    {"md": write_md, "docx": write_docx, "pdf": write_pdf}[kind](doc, target)
    return unprintable(doc) if kind == "pdf" else []
