"""Render a SOP doc model to a controlled-document DOCX (python-docx).

Realism features: cover page, document control + approval block, revision history, running header/footer with
PAGE / NUMPAGES fields, Heading 1-3 styles with numbering text, tables with repeated header rows (w:tblHeader),
horizontal (gridSpan) and vertical (vMerge) merged cells, footnotes under tables, shaded note boxes.
"""
from __future__ import annotations

from docx import Document
from docx.enum.section import WD_ORIENT
from docx.enum.table import WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH, WD_BREAK
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Mm, Pt, RGBColor

from common import COMPANY, header_grid, runs, vertical_merges

NAVY = RGBColor(0x1F, 0x3A, 0x5F)


def shade(cell, hex_fill):
    tcPr = cell._tc.get_or_add_tcPr()
    shd = OxmlElement("w:shd")
    shd.set(qn("w:val"), "clear")
    shd.set(qn("w:color"), "auto")
    shd.set(qn("w:fill"), hex_fill)
    tcPr.append(shd)


def repeat_header(row):
    trPr = row._tr.get_or_add_trPr()
    el = OxmlElement("w:tblHeader")
    el.set(qn("w:val"), "true")
    trPr.append(el)


def add_runs(par, text, size=None, bold=False, italic=False, color=None):
    for kind, val in runs(text):
        r = par.add_run(val)
        r.bold = bold or kind == "bold"
        r.italic = italic
        if kind == "sup":
            r.font.superscript = True
        if size:
            r.font.size = Pt(size)
        if color:
            r.font.color.rgb = color
    return par


def add_field(par, instr):
    r = par.add_run()
    b = OxmlElement("w:fldChar"); b.set(qn("w:fldCharType"), "begin")
    i = OxmlElement("w:instrText"); i.set(qn("xml:space"), "preserve"); i.text = instr
    s = OxmlElement("w:fldChar"); s.set(qn("w:fldCharType"), "separate")
    t = OxmlElement("w:t"); t.text = "1"
    e = OxmlElement("w:fldChar"); e.set(qn("w:fldCharType"), "end")
    for el in (b, i, s, t, e):
        r._r.append(el)
    r.font.size = Pt(8)


def set_cell(cell, text, size=8, bold=False, align=None):
    cell.text = ""
    p = cell.paragraphs[0]
    p.paragraph_format.space_after = Pt(0)
    if align:
        p.alignment = align
    add_runs(p, str(text), size=size, bold=bold)


def setup(doc_model):
    d = Document()
    st = d.styles["Normal"]
    st.font.name = "Calibri"
    st.font.size = Pt(10.5)
    for lvl, size in ((1, 14), (2, 12), (3, 11)):
        hs = d.styles[f"Heading {lvl}"]
        hs.font.name = "Calibri"
        hs.font.size = Pt(size)
        hs.font.color.rgb = NAVY
    sec = d.sections[0]
    if doc_model.get("landscape"):
        sec.orientation = WD_ORIENT.LANDSCAPE
        sec.page_width, sec.page_height = sec.page_height, sec.page_width
    sec.left_margin = sec.right_margin = Mm(20)
    sec.top_margin = sec.bottom_margin = Mm(22)
    sec.different_first_page_header_footer = True
    # running header / footer (not on the cover page)
    hp = sec.header.paragraphs[0]
    add_runs(hp, f"{COMPANY}\t\t{doc_model['doc_id']} | {doc_model['title']}", size=8, color=NAVY)
    fp = sec.footer.paragraphs[0]
    add_runs(fp, f"Version {doc_model['version']} | Effective {doc_model['effective_date']} | "
                 f"{doc_model['classification']} — Controlled copy\t\tPage ", size=8)
    add_field(fp, "PAGE")
    add_runs(fp, " of ", size=8)
    add_field(fp, "NUMPAGES")
    cp = sec.first_page_footer.paragraphs[0]
    cp.alignment = WD_ALIGN_PARAGRAPH.CENTER
    add_runs(cp, f"{doc_model['classification']} — Controlled copy. Uncontrolled when printed.", size=8, italic=True)
    return d


def width(d):
    sec = d.sections[0]
    return sec.page_width - sec.left_margin - sec.right_margin


def simple_table(d, header, rows, rel_widths, repeat=True, key_col=False):
    t = d.add_table(rows=0, cols=len(rel_widths))
    t.style = "Table Grid"
    t.alignment = WD_TABLE_ALIGNMENT.CENTER
    total = sum(rel_widths)
    W = width(d)
    if header:
        cells = t.add_row().cells
        for i, h in enumerate(header):
            set_cell(cells[i], h, bold=True)
            shade(cells[i], "D9E2EF")
        if repeat:
            repeat_header(t.rows[0])
    for r in rows:
        cells = t.add_row().cells
        for i, v in enumerate(r):
            set_cell(cells[i], v, bold=key_col and i == 0)
            if key_col and i == 0:
                shade(cells[i], "D9E2EF")
    for row in t.rows:
        for i, c in enumerate(row.cells):
            c.width = int(W * rel_widths[i] / total)
    return t


def front_matter(d, doc):
    for _ in range(5):
        d.add_paragraph()
    for text, size, bold in ((COMPANY, 16, True), ("Master Data Management — Vendor Master", 12, False), ("", 12, False),
                             (doc["title"], 24, True), ("", 10, False),
                             (f"{doc.get('doc_type', 'Standard Operating Procedure')}  ·  {doc['doc_id']}", 12, False),
                             (f"Version {doc['version']}  ·  Effective {doc['effective_date']}", 12, False)):
        p = d.add_paragraph()
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        add_runs(p, text, size=size, bold=bold, color=NAVY if bold else None)
    for _ in range(3):
        d.add_paragraph()
    simple_table(d, None, [
        ("Document owner", doc["owner"]), ("Classification", doc["classification"]),
        ("Applies to", doc.get("applies_to", "All business units and plants in India")),
        ("Supersedes", doc.get("supersedes", "—")),
    ], [1, 2.6], key_col=True)
    d.add_paragraph().add_run().add_break(WD_BREAK.PAGE)
    d.add_heading("Document Control", level=1)
    simple_table(d, ["Action", "Name", "Designation", "Date", "Signature"], [
        [a["action"], a["name"], a["designation"], str(a["date"]), a.get("signature", "Signed electronically (DMS)")]
        for a in doc["approval"]], [1, 1.4, 2, 1, 1.5], repeat=False)
    d.add_heading("Revision History", level=2)
    simple_table(d, ["Version", "Date", "Author", "Summary of change"],
                 [[str(r["version"]), str(r["date"]), r["author"], r["change"]] for r in doc["revision_history"]],
                 [0.8, 1, 1.5, 4])
    if doc.get("related_documents"):
        d.add_heading("Related Documents", level=2)
        simple_table(d, ["Document", "Title"], [[x["id"], x["title"]] for x in doc["related_documents"]], [1.3, 4],
                     repeat=False)
    d.add_paragraph().add_run().add_break(WD_BREAK.PAGE)


def data_table(d, tbl):
    cap = d.add_paragraph()
    cap.paragraph_format.keep_with_next = True
    add_runs(cap, f"Table {tbl['id']}: {tbl['caption']}", size=9.5, bold=True)
    grid = header_grid(tbl["header"])
    nh, n_cols = len(grid), len(grid[0])
    rows = tbl["rows"]
    size = tbl.get("font_size", 8)
    t = d.add_table(rows=nh + len(rows), cols=n_cols)
    t.style = "Table Grid"
    t.alignment = WD_TABLE_ALIGNMENT.CENTER
    for r in range(nh):
        repeat_header(t.rows[r])
        for c in range(n_cols):
            shade(t.cell(r, c), "D9E2EF")
    for r, row in enumerate(grid):
        for c, cell in enumerate(row):
            if cell is None:
                continue
            target = t.cell(r, c)
            if cell["colspan"] > 1 or cell["rowspan"] > 1:
                target = target.merge(t.cell(r + cell["rowspan"] - 1, c + cell["colspan"] - 1))
            set_cell(target, cell["text"], size=size, bold=True, align=WD_ALIGN_PARAGRAPH.CENTER)
    merges = vertical_merges(rows, tbl.get("merge_cols", []))
    covered = {(r, c) for c, s, e in merges for r in range(s + 1, e + 1)}
    for ri, row in enumerate(rows):
        assert len(row) == n_cols, f"{tbl['id']}: row {ri} has {len(row)} cells, expected {n_cols}"
        for ci, v in enumerate(row):
            if (ri, ci) in covered:
                continue
            align = WD_ALIGN_PARAGRAPH.CENTER if ci in tbl.get("center_cols", []) else None
            set_cell(t.cell(nh + ri, ci), v, size=size, align=align)
    for c, s, e in merges:
        merged = t.cell(nh + s, c).merge(t.cell(nh + e, c))
        set_cell(merged, rows[s][c], size=size)
    rel = tbl.get("widths") or [1] * n_cols
    W = width(d)
    for row in t.rows:
        for i in range(n_cols):
            row.cells[i].width = int(W * rel[i] / sum(rel))
    for fn in tbl.get("footnotes", []) or []:
        p = d.add_paragraph()
        p.paragraph_format.space_after = Pt(1)
        add_runs(p, f"^({fn['mark']}) {fn['text']}", size=8, italic=True)
    d.add_paragraph()


def note_box(d, text, label="Note"):
    t = d.add_table(rows=1, cols=1)
    t.style = "Table Grid"
    c = t.cell(0, 0)
    shade(c, "F3F6FA")
    set_cell(c, f"**{label}:** {text}", size=9.5)
    d.add_paragraph()


def render_blocks(d, blocks):
    for b in blocks or []:
        if "p" in b:
            add_runs(d.add_paragraph(), b["p"])
        elif "bullets" in b:
            for x in b["bullets"]:
                add_runs(d.add_paragraph(style="List Bullet"), x)
        elif "numbered" in b:
            for x in b["numbered"]:
                add_runs(d.add_paragraph(style="List Number"), x)
        elif "note" in b:
            note_box(d, b["note"], b.get("label", "Note"))
        elif "table" in b:
            data_table(d, b["table"])
        elif "kv" in b:
            simple_table(d, None, [(k, v) for k, v in b["kv"]], [1.3, 3.5], key_col=True)
            d.add_paragraph()
        elif "page_break" in b:
            d.add_paragraph().add_run().add_break(WD_BREAK.PAGE)


def render_sections(d, sections, depth=1):
    for s in sections or []:
        d.add_heading(f"{s['num']}  {s['title']}", level=min(depth, 3))
        render_blocks(d, s.get("blocks"))
        render_sections(d, s.get("sections"), depth + 1)


def render(doc, path):
    d = setup(doc)
    d.core_properties.title = f"{doc['doc_id']} {doc['title']}"
    d.core_properties.author = COMPANY
    d.core_properties.subject = f"Version {doc['version']}"
    front_matter(d, doc)
    render_sections(d, doc["sections"])
    render_sections(d, doc.get("annexures"))
    d.save(str(path))
