"""DOCX -> ParsedDoc (python-docx + raw WordprocessingML for merges).

Walks the body in order (paragraphs and tables interleaved). Headings come from Heading 1-3 styles with a numbering
prefix; tables keep w:tblHeader rows as header rows, w:gridSpan (horizontal) and w:vMerge (vertical) merges are
expanded; superscript runs become ^(x) markers; single-cell shaded tables are note boxes; italic small paragraphs
after a table that start with a superscript are its footnotes. DOCX has no fixed pagination, so pages are None.
"""
from __future__ import annotations

import re
from pathlib import Path

import docx
from docx.oxml.ns import qn
from docx.table import Table as DocxTable
from docx.text.paragraph import Paragraph

from app.rag.ingest.model import CAPTION_RE, HEADING_RE, Block, ParsedDoc, Section, Table, norm


def para_text(p_el) -> tuple[str, bool, bool]:
    """Text of a w:p element with ^(x) for superscript runs; returns (text, starts_with_sup, all_italic)."""
    out, first_sup, italic_all, seen = [], False, True, False
    for r in p_el.iter(qn("w:r")):
        t = "".join(x.text or "" for x in r.iter(qn("w:t")))
        if not t:
            continue
        rpr = r.find(qn("w:rPr"))
        va = rpr.find(qn("w:vertAlign")) if rpr is not None else None
        sup = va is not None and va.get(qn("w:val")) == "superscript"
        it = rpr is not None and rpr.find(qn("w:i")) is not None
        if not seen:
            first_sup, seen = sup and bool(t.strip()), True
        italic_all = italic_all and it
        out.append(f"^({t.strip()})" if sup and t.strip() else t)
    return "".join(out), first_sup, italic_all and seen


def cell_text(tc) -> str:
    return " ".join(t for t, _, _ in (para_text(p) for p in tc.iter(qn("w:p"))) if t.strip()).strip()


def is_bold_para(p_el) -> bool:
    runs = [r for r in p_el.iter(qn("w:r")) if "".join(x.text or "" for x in r.iter(qn("w:t"))).strip()]
    return bool(runs) and all((r.find(qn("w:rPr")) is not None and r.find(qn("w:rPr")).find(qn("w:b")) is not None) for r in runs)


def read_table(tbl_el) -> tuple[list[list[str | None]], list[list[str | None]]]:
    """Returns (header_rows, body_rows) with None for cells covered by a merge."""
    grid: list[list[str | None]] = []
    header_flags: list[bool] = []
    for tr in tbl_el.findall(qn("w:tr")):
        trpr = tr.find(qn("w:trPr"))
        header_flags.append(trpr is not None and trpr.find(qn("w:tblHeader")) is not None)
        row: list[str | None] = []
        for tc in tr.findall(qn("w:tc")):
            tcpr = tc.find(qn("w:tcPr"))
            span = 1
            vmerge = None
            if tcpr is not None:
                gs = tcpr.find(qn("w:gridSpan"))
                span = int(gs.get(qn("w:val"))) if gs is not None else 1
                vm = tcpr.find(qn("w:vMerge"))
                if vm is not None:
                    vmerge = vm.get(qn("w:val")) or "continue"
            text = None if vmerge == "continue" else cell_text(tc)
            row.append(text)
            row.extend([None] * (span - 1))
        grid.append(row)
    n_header = 0
    for f in header_flags:
        if not f:
            break
        n_header += 1
    return grid[:n_header], grid[n_header:]


def parse_docx(path: Path) -> ParsedDoc:
    d = docx.Document(str(path))
    body = d.element.body
    meta: dict = {}
    front: list[Block] = []
    front_tables: list[Table] = []
    sections: list[Section] = []
    tables: dict[str, Table] = {}
    cur: Section | None = None
    pending_caption: tuple[str, str] | None = None
    last_table: Table | None = None
    cover_lines: list[tuple[str, float | None, bool]] = []
    in_front = True

    def target():
        return cur.blocks if cur else front

    for el in body.iterchildren():
        tag = el.tag.split("}")[1]
        if tag == "p":
            p = Paragraph(el, d)
            text, first_sup, italic = para_text(el)
            text = text.strip()
            style = p.style.name if p.style is not None else ""
            if not text:
                continue
            if style.startswith("Heading"):
                level = int(style.split()[-1]) if style.split()[-1].isdigit() else 1
                m = HEADING_RE.match(text)
                if m:
                    in_front = False
                    cur = Section(m.group("num"), m.group("title").strip(), level)
                    sections.append(cur)
                    last_table = None
                else:
                    front.append(Block("p", text=text))
                continue
            if in_front and not front_tables:
                size = None
                for r in p.runs:
                    if r.font.size:
                        size = r.font.size.pt
                cover_lines.append((text, size, is_bold_para(el)))
                continue
            if last_table is not None and italic and first_sup:
                m = re.match(r"^\^\(([^)]+)\)\s*(.*)$", text)
                if m:
                    last_table.footnotes[m.group(1)] = m.group(2).strip()
                    continue
            mcap = CAPTION_RE.match(text)
            if mcap and is_bold_para(el):
                pending_caption = (mcap.group("num"), mcap.group("cap").strip())
                continue
            last_table = None
            if style == "List Bullet":
                tgt = target()
                if tgt and tgt[-1].kind == "bullets":
                    tgt[-1].items.append(text)
                else:
                    tgt.append(Block("bullets", items=[text]))
            elif style == "List Number":
                tgt = target()
                if tgt and tgt[-1].kind == "numbered":
                    tgt[-1].items.append(text)
                else:
                    tgt.append(Block("numbered", items=[text]))
            else:
                target().append(Block("p", text=text))
        elif tag == "tbl":
            hdr, rows = read_table(el)
            n_cols = max((len(r) for r in hdr + rows), default=0)
            if n_cols == 1 and len(hdr + rows) == 1 and not pending_caption:       # note box
                txt = (hdr + rows)[0][0] or ""
                label, _, rest = txt.partition(":")
                target().append(Block("note", text=rest.strip(), label=label.strip()))
                continue
            if pending_caption:
                num, cap = pending_caption
                tb = Table(num, cap, hdr, [list(r) for r in rows], section=cur.number if cur else None)
                _fill_down(tb)
                tables[num] = tb
                target().append(Block("table", table=num))
                last_table = tb
                pending_caption = None
            else:
                if not hdr and rows and all(len(r) == 2 for r in rows):
                    hdr_rows, body_rows = [], rows                         # key/value table (cover)
                else:
                    hdr_rows, body_rows = (hdr, rows) if hdr else (rows[:1], rows[1:])
                tb = Table(f"front-{len(front_tables) + 1}", "", hdr_rows, [list(r) for r in body_rows])
                front_tables.append(tb)
    meta.update(cover_meta(cover_lines, front_tables))
    meta.update(front_meta(front_tables))
    return ParsedDoc(meta, front, front_tables, sections, tables, None)


def _fill_down(tb: Table):
    for i, r in enumerate(tb.rows):
        for c, v in enumerate(r):
            if v is None:
                r[c] = tb.rows[i - 1][c] if i else ""


def cover_meta(lines, front_tables) -> dict:
    text = "\n".join(t for t, _, _ in lines)
    meta: dict = {}
    big = [t for t, size, _ in lines if size and size >= 18]
    meta["title"] = " ".join(big)
    if m := re.search(r"\b((?:SOP|WI)-MDM-\d{3})\b", text):
        meta["doc_id"] = m.group(1)
    if m := re.search(r"Version\s+([\d.]+)", text):
        meta["version"] = m.group(1)
    if m := re.search(r"Effective\s+(\d{4}-\d{2}-\d{2})", text):
        meta["effective_date"] = m.group(1)
    dt = re.search(r"^(Standard Operating Procedure|Policy|Standard|Work Instruction)\s+·", text, re.M)
    meta["doc_type"] = dt.group(1) if dt else None
    meta["status"] = "superseded" if "SUPERSEDED" in text else "effective"
    for tb in front_tables[:1]:
        for row in tb.rows:
            if len(row) >= 2 and row[0]:
                k = norm(row[0]).lower()
                if k in ("document owner", "classification", "applies to", "supersedes"):
                    meta[k.replace(" ", "_")] = norm(row[1])
    return meta


def front_meta(front_tables: list[Table]) -> dict:
    from app.rag.ingest.parse_pdf import front_meta as _fm
    return _fm(front_tables)
