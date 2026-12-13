"""Render a SOP doc model to a controlled-document PDF (reportlab platypus).

Realism features: cover page, document control + approval block, revision history, running header/footer
("Page x of y"), numbered headings, multi-page LongTables with repeated header rows, horizontal and vertical
merged cells, footnotes under tables, notes boxes, and optional rows that split across a page break.
"""
from __future__ import annotations

from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas as rl_canvas
from reportlab.platypus import (
    BaseDocTemplate, CondPageBreak, Frame, KeepTogether, LongTable, NextPageTemplate, PageBreak, PageTemplate,
    Paragraph, Spacer, Table, TableStyle,
)

from common import COMPANY, header_grid, runs, vertical_merges

FONT_DIR = "C:/Windows/Fonts/"
pdfmetrics.registerFont(TTFont("Arial", FONT_DIR + "arial.ttf"))
pdfmetrics.registerFont(TTFont("Arial-Bold", FONT_DIR + "arialbd.ttf"))
pdfmetrics.registerFont(TTFont("Arial-Italic", FONT_DIR + "ariali.ttf"))
pdfmetrics.registerFont(TTFont("Arial-BoldItalic", FONT_DIR + "arialbi.ttf"))
from reportlab.pdfbase.pdfmetrics import registerFontFamily  # noqa: E402

registerFontFamily("Arial", normal="Arial", bold="Arial-Bold", italic="Arial-Italic", boldItalic="Arial-BoldItalic")

NAVY = colors.HexColor("#1F3A5F")
HEAD_BG = colors.HexColor("#D9E2EF")
GRID = colors.HexColor("#7A8699")
NOTE_BG = colors.HexColor("#F3F6FA")

S = {
    "body": ParagraphStyle("body", fontName="Arial", fontSize=9.5, leading=13, spaceAfter=5),
    "bullet": ParagraphStyle("bullet", fontName="Arial", fontSize=9.5, leading=13, leftIndent=14, bulletIndent=4, spaceAfter=2),
    "h1": ParagraphStyle("h1", fontName="Arial-Bold", fontSize=13, leading=17, spaceBefore=10, spaceAfter=6, textColor=NAVY),
    "h2": ParagraphStyle("h2", fontName="Arial-Bold", fontSize=11, leading=14, spaceBefore=8, spaceAfter=4, textColor=NAVY),
    "h3": ParagraphStyle("h3", fontName="Arial-Bold", fontSize=9.8, leading=13, spaceBefore=6, spaceAfter=3),
    "caption": ParagraphStyle("caption", fontName="Arial-Bold", fontSize=9, leading=12, spaceBefore=6, spaceAfter=3),
    "cell": ParagraphStyle("cell", fontName="Arial", fontSize=8, leading=10),
    "cellh": ParagraphStyle("cellh", fontName="Arial-Bold", fontSize=8, leading=10, alignment=TA_CENTER),
    "foot": ParagraphStyle("foot", fontName="Arial-Italic", fontSize=7.5, leading=9.5, leftIndent=4, spaceAfter=1),
    "note": ParagraphStyle("note", fontName="Arial", fontSize=9, leading=12),
    "cover_t": ParagraphStyle("cover_t", fontName="Arial-Bold", fontSize=22, leading=28, alignment=TA_CENTER, textColor=NAVY),
    "cover_s": ParagraphStyle("cover_s", fontName="Arial", fontSize=12, leading=16, alignment=TA_CENTER),
    "cover_c": ParagraphStyle("cover_c", fontName="Arial-Bold", fontSize=14, leading=18, alignment=TA_CENTER),
}


def _html(text: str) -> str:
    html = []
    for kind, val in runs(text):
        v = escape(str(val))
        if kind == "bold":
            html.append(f"<b>{v}</b>")
        elif kind == "sup":
            html.append(f"<super>{v}</super>")
        else:
            html.append(v)
    return "".join(html).replace("\n", "<br/>")


def mk(text: str, style: str = "body", size: float | None = None) -> Paragraph:
    st = S[style]
    if size:
        st = ParagraphStyle(f"{style}_{size}", parent=st, fontSize=size, leading=size * 1.25)
    return Paragraph(_html(text), st)


class NumberedCanvas(rl_canvas.Canvas):
    """Two-pass canvas so the footer can say 'Page x of y'."""

    def __init__(self, *a, doc_meta=None, **k):
        super().__init__(*a, **k)
        self._saved = []
        self._meta = doc_meta

    def showPage(self):
        self._saved.append(dict(self.__dict__))
        self._startPage()

    def save(self):
        total = len(self._saved)
        for state in self._saved:
            self.__dict__.update(state)
            self._decorate(total)
            super().showPage()
        super().save()

    def _decorate(self, total):
        m = self._meta
        w, h = self._pagesize
        page = self._pageNumber
        if page == 1:
            self.setFont("Arial", 8)
            self.setFillColor(colors.grey)
            self.drawCentredString(w / 2, 12 * mm, f"{m['classification']} — Controlled copy. Uncontrolled when printed.")
            return
        self.setStrokeColor(NAVY)
        self.setLineWidth(0.6)
        self.line(18 * mm, h - 16 * mm, w - 18 * mm, h - 16 * mm)
        self.setFont("Arial-Bold", 8)
        self.setFillColor(NAVY)
        self.drawString(18 * mm, h - 14 * mm, COMPANY)
        self.setFont("Arial", 8)
        self.drawRightString(w - 18 * mm, h - 14 * mm, f"{m['doc_id']} | {m['title']}")
        self.line(18 * mm, 15 * mm, w - 18 * mm, 15 * mm)
        self.setFillColor(colors.black)
        self.drawString(18 * mm, 11 * mm, f"Version {m['version']} | Effective {m['effective_date']} | {m['classification']}")
        self.drawRightString(w - 18 * mm, 11 * mm, f"Page {page} of {total}")
        if m.get("status") == "superseded":
            self.saveState()
            self.setFont("Arial-Bold", 60)
            self.setFillColor(colors.Color(0.85, 0.2, 0.2, alpha=0.15))
            self.translate(w / 2, h / 2)
            self.rotate(40)
            self.drawCentredString(0, 0, "SUPERSEDED")
            self.restoreState()


def kv_table(rows, widths):
    data = [[mk(k, "cellh"), mk(v, "cell")] for k, v in rows]
    t = Table(data, colWidths=widths)
    t.setStyle(TableStyle([
        ("GRID", (0, 0), (-1, -1), 0.5, GRID), ("BACKGROUND", (0, 0), (0, -1), HEAD_BG),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"), ("TOPPADDING", (0, 0), (-1, -1), 3), ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
    ]))
    return t


def grid_table(header, rows, widths, repeat=True):
    data = [[mk(c, "cellh") for c in header]] + [[mk(c, "cell") for c in r] for r in rows]
    t = Table(data, colWidths=widths, repeatRows=1 if repeat else 0)
    t.setStyle(TableStyle([
        ("GRID", (0, 0), (-1, -1), 0.5, GRID), ("BACKGROUND", (0, 0), (-1, 0), HEAD_BG),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
    ]))
    return t


def front_matter(doc, avail_w):
    story = [Spacer(1, 35 * mm), mk(COMPANY, "cover_c"), Spacer(1, 6 * mm),
             mk("Master Data Management — Vendor Master", "cover_s"), Spacer(1, 18 * mm),
             mk(doc["title"], "cover_t"), Spacer(1, 8 * mm),
             mk(f"{doc.get('doc_type', 'Standard Operating Procedure')}  ·  {doc['doc_id']}", "cover_s"), Spacer(1, 4 * mm),
             mk(f"Version {doc['version']}  ·  Effective {doc['effective_date']}", "cover_s"), Spacer(1, 25 * mm)]
    if doc.get("status") == "superseded":
        story += [mk(f"**SUPERSEDED** by version {doc.get('superseded_by', '')} — retained for reference only.", "cover_s"),
                  Spacer(1, 8 * mm)]
    story.append(kv_table([
        ("Document owner", doc["owner"]), ("Classification", doc["classification"]),
        ("Applies to", doc.get("applies_to", "All business units and plants in India")),
        ("Supersedes", doc.get("supersedes", "—")),
    ], [45 * mm, avail_w - 45 * mm]))
    story += [NextPageTemplate("body"), PageBreak(), mk("Document Control", "h1")]
    ab = doc["approval"]
    story.append(grid_table(["Action", "Name", "Designation", "Date", "Signature"], [
        [a["action"], a["name"], a["designation"], str(a["date"]), a.get("signature", "Signed electronically (DMS)")]
        for a in ab
    ], [24 * mm, 34 * mm, avail_w - 24 * mm - 34 * mm - 22 * mm - 36 * mm, 22 * mm, 36 * mm], repeat=False))
    story += [Spacer(1, 6 * mm), mk("Revision History", "h2")]
    story.append(grid_table(["Version", "Date", "Author", "Summary of change"], [
        [str(r["version"]), str(r["date"]), r["author"], r["change"]] for r in doc["revision_history"]
    ], [18 * mm, 24 * mm, 36 * mm, avail_w - 78 * mm]))
    if doc.get("related_documents"):
        story += [Spacer(1, 6 * mm), mk("Related Documents", "h2")]
        story.append(grid_table(["Document", "Title"], [[d["id"], d["title"]] for d in doc["related_documents"]],
                                [36 * mm, avail_w - 36 * mm], repeat=False))
    story.append(PageBreak())
    return story


def data_table(tbl, avail_w):
    header_rows = tbl["header"]
    grid = header_grid(header_rows)
    n_cols = len(grid[0])
    nh = len(header_rows)
    rel = tbl.get("widths") or [1] * n_cols
    widths = [avail_w * w / sum(rel) for w in rel]
    size = tbl.get("font_size", 8)
    data, style = [], [
        ("GRID", (0, 0), (-1, -1), 0.5, GRID),
        ("BACKGROUND", (0, 0), (-1, nh - 1), HEAD_BG),
        ("VALIGN", (0, 0), (-1, nh - 1), "MIDDLE"),
        ("VALIGN", (0, nh), (-1, -1), "TOP"),
        ("TOPPADDING", (0, 0), (-1, -1), 2.5), ("BOTTOMPADDING", (0, 0), (-1, -1), 2.5),
        ("LEFTPADDING", (0, 0), (-1, -1), 3), ("RIGHTPADDING", (0, 0), (-1, -1), 3),
    ]
    hstyle = ParagraphStyle("hh", parent=S["cellh"], fontSize=size, leading=size * 1.25)
    for r, row in enumerate(grid):
        line = []
        for c, cell in enumerate(row):
            if cell is None:
                line.append("")
                continue
            line.append(Paragraph(escape(cell["text"]), hstyle))
            if cell["colspan"] > 1 or cell["rowspan"] > 1:
                style.append(("SPAN", (c, r), (c + cell["colspan"] - 1, r + cell["rowspan"] - 1)))
        data.append(line)
    rows = tbl["rows"]
    merges = vertical_merges(rows, tbl.get("merge_cols", []))
    covered = {(r, c) for c, s, e in merges for r in range(s + 1, e + 1)}
    for ri, row in enumerate(rows):
        assert len(row) == n_cols, f"{tbl['id']}: row {ri} has {len(row)} cells, expected {n_cols}"
        data.append(["" if (ri, ci) in covered else mk(str(v), "cell", size) for ci, v in enumerate(row)])
    for c, s, e in merges:
        style.append(("SPAN", (c, nh + s), (c, nh + e)))
        style.append(("BACKGROUND", (c, nh + s), (c, nh + e), colors.HexColor("#F7F9FC")))
    for c in tbl.get("center_cols", []):
        style.append(("ALIGN", (c, nh), (c, -1), "CENTER"))
    t = LongTable(data, colWidths=widths, repeatRows=nh, splitInRow=1 if tbl.get("split_rows") else 0,
                  splitByRow=1)
    t.setStyle(TableStyle(style))
    out = [KeepTogether([mk(f"Table {tbl['id']}: {tbl['caption']}", "caption")]), t]
    for fn in tbl.get("footnotes", []) or []:
        out.append(mk(f"^({fn['mark']}) {fn['text']}", "foot"))
    out.append(Spacer(1, 4 * mm))
    return out


def render_blocks(blocks, avail_w):
    out = []
    for b in blocks or []:
        if "p" in b:
            out.append(mk(b["p"]))
        elif "bullets" in b:
            out += [Paragraph(_html(x), S["bullet"], bulletText="•") for x in b["bullets"]]
        elif "numbered" in b:
            out += [Paragraph(_html(x), S["bullet"], bulletText=f"{i}.") for i, x in enumerate(b["numbered"], 1)]
        elif "note" in b:
            label = b.get("label", "Note")
            t = Table([[mk(f"**{label}:** {b['note']}", "note")]], colWidths=[avail_w])
            t.setStyle(TableStyle([("BOX", (0, 0), (-1, -1), 0.6, NAVY), ("BACKGROUND", (0, 0), (-1, -1), NOTE_BG),
                                   ("LEFTPADDING", (0, 0), (-1, -1), 6), ("TOPPADDING", (0, 0), (-1, -1), 4),
                                   ("BOTTOMPADDING", (0, 0), (-1, -1), 4)]))
            out += [t, Spacer(1, 3 * mm)]
        elif "table" in b:
            out += data_table(b["table"], avail_w)
        elif "kv" in b:
            out += [kv_table([(k, v) for k, v in b["kv"]], [50 * mm, avail_w - 50 * mm]), Spacer(1, 3 * mm)]
        elif "page_break" in b:
            out.append(PageBreak())
    return out


def render_sections(sections, avail_w, depth=1):
    out = []
    for s in sections or []:
        style = {1: "h1", 2: "h2"}.get(depth, "h3")
        out.append(CondPageBreak(25 * mm))
        out.append(mk(f"{s['num']}  {s['title']}", style))
        out += render_blocks(s.get("blocks"), avail_w)
        out += render_sections(s.get("sections"), avail_w, depth + 1)
    return out


def render(doc, path):
    size = landscape(A4) if doc.get("landscape") else A4
    w, h = size
    margin = 18 * mm
    avail_w = w - 2 * margin
    frame_cover = Frame(margin, 20 * mm, avail_w, h - 40 * mm, id="cover")
    frame_body = Frame(margin, 19 * mm, avail_w, h - 19 * mm - 20 * mm, id="body")
    d = BaseDocTemplate(str(path), pagesize=size, title=f"{doc['doc_id']} {doc['title']}", author=COMPANY,
                        subject=f"Version {doc['version']}", leftMargin=margin, rightMargin=margin)
    d.addPageTemplates([PageTemplate("cover", [frame_cover]), PageTemplate("body", [frame_body])])
    story = front_matter(doc, avail_w) + render_sections(doc["sections"], avail_w)
    if doc.get("annexures"):
        story += render_sections(doc["annexures"], avail_w)
    meta = {k: str(doc.get(k, "")) for k in ("doc_id", "title", "version", "effective_date", "classification", "status")}
    d.build(story, canvasmaker=lambda *a, **k: NumberedCanvas(*a, doc_meta=meta, **k))
