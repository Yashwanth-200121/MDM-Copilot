"""Layout-agnostic parser for SOPs that do not follow our template (parse_pdf / parse_docx expect the generated SOP
layout: numbered headings, "Table 4-1:" captions, a cover page with the SOP number). Real documents from the MDM team,
SharePoint or Confluence often look different, so this one only relies on what almost every document has:

  PDF       headings = lines in a larger or bold font than the body text; no headings found -> one section per page
  DOCX      headings = Word "Heading n" / "Title" styles (or a short all-bold paragraph); tables kept as tables
  HTML      <h1>-<h4> headings, <p>/<li> text, <table> tables (Confluence pages, intranet pages)
  TXT / MD  "#" Markdown headings, else blank-line paragraphs under one section

Output is the same ParsedDoc the template parsers produce, so chunking, search and citations work unchanged. Section
numbers are assigned in order ("1", "2", ...). Table numbers follow the section ("3-1" = first table in section 3).
Metadata (doc_id, version, title) comes from the person or connector that added the file; see app/sources/pipeline.py.
"""
from __future__ import annotations

import re
from collections import Counter
from html.parser import HTMLParser
from pathlib import Path

from app.rag.ingest.model import Block, ParsedDoc, Section, Table, norm

SUPPORTED = (".pdf", ".docx", ".txt", ".md", ".html", ".htm")


class _Builder:
    """Collects sections in reading order. A heading only becomes a section once text or a table follows it, so empty
    headings (a cover page title, a heading straight before a sub-heading) never leave empty sections."""

    def __init__(self):
        self.sections: list[Section] = []
        self.tables: dict[str, Table] = {}
        self.pending: tuple[str, int | None] | None = None

    def heading(self, title: str, level: int = 1, page: int | None = None):
        title = norm(title)[:160]
        if title:
            self.pending = (title, page)

    def _cur(self, page):
        if self.pending or not self.sections:
            title, hp = self.pending or ("Introduction", page)
            self.sections.append(Section(str(len(self.sections) + 1), title, 1, [], hp or page, hp or page))
            self.pending = None
        s = self.sections[-1]
        if page:
            s.page_start = s.page_start or page
            s.page_end = max(s.page_end or page, page)
        return s

    def para(self, text: str, page: int | None = None, kind: str = "p"):
        text = norm(text)
        if not text:
            return
        s = self._cur(page)
        if kind == "li" and s.blocks and s.blocks[-1].kind == "bullets":
            s.blocks[-1].items.append(text)
        elif kind == "li":
            s.blocks.append(Block("bullets", items=[text], page=page))
        else:
            s.blocks.append(Block("p", text=text, page=page))

    def table(self, rows: list[list[str]], page: int | None = None, caption: str | None = None):
        rows = [[norm(c) for c in r] for r in rows if any(norm(c) for c in r)]
        if len(rows) < 2:
            for r in rows:
                self.para(" | ".join(c for c in r if c), page)
            return
        s = self._cur(page)
        width = max(len(r) for r in rows)
        rows = [r + [""] * (width - len(r)) for r in rows]
        n = sum(1 for t in self.tables.values() if t.section == s.number) + 1
        number = f"{s.number}-{n}"
        cap = caption or (s.title if n == 1 else f"{s.title} ({n})")
        self.tables[number] = Table(number, cap, [rows[0]], rows[1:], {}, page, page, s.number)
        s.blocks.append(Block("table", table=number, page=page))

    def done(self, meta: dict, pages: int | None) -> ParsedDoc:
        if not self.sections:
            raise ValueError("No text found in the document (is it a scanned image? OCR is not supported yet).")
        return ParsedDoc(meta, [], [], self.sections, self.tables, pages)


# ------------------------------------------------------------------------------------------------------------- PDF
def _pdf(path: Path) -> ParsedDoc:
    import pymupdf
    b = _Builder()
    doc = pymupdf.open(path)
    lines = []                                   # (page, size, bold, text)
    for pno, page in enumerate(doc, 1):
        for blk in page.get_text("dict")["blocks"]:
            for ln in blk.get("lines", []):
                spans = [s for s in ln["spans"] if s["text"].strip()]
                if not spans:
                    continue
                text = "".join(s["text"] for s in spans)
                size = max(s["size"] for s in spans)
                bold = all("bold" in s["font"].lower() or s["flags"] & 16 for s in spans)
                lines.append((pno, round(size, 1), bold, text))
            lines.append((pno, 0, False, ""))       # block break
    sizes = Counter(sz for _, sz, _, t in lines if t and len(t) > 30)
    body = sizes.most_common(1)[0][0] if sizes else 10
    title = None
    is_head = lambda sz, bold, t: (t and len(t) < 120 and not t.rstrip().endswith((".", ",", ";"))
                                   and (sz >= body * 1.15 or (bold and sz >= body)))
    heads = sum(1 for _, sz, bo, t in lines if is_head(sz, bo, t))
    buf, buf_page, page_section = [], None, None

    def flush():
        nonlocal buf
        if buf:
            b.para(" ".join(buf), buf_page)
        buf = []

    for pno, sz, bold, text in lines:
        if not text:
            flush()
            continue
        if heads >= 2 and is_head(sz, bold, text):
            flush()
            if title is None and pno == 1 and sz >= body * 1.4:
                title = norm(text)
            b.heading(text, page=pno)
            continue
        if heads < 2 and page_section != pno:          # no headings in this document: one section per page
            flush()
            b.heading(f"Page {pno}", page=pno)
            page_section = pno
        if not buf:
            buf_page = pno
        buf.append(text.strip())
    flush()
    meta = {"title": title or norm(doc.metadata.get("title") or "") or None}
    return b.done(meta, len(doc))


# ------------------------------------------------------------------------------------------------------------ DOCX
def _docx(path: Path) -> ParsedDoc:
    import docx
    from docx.table import Table as DocxTable
    from docx.text.paragraph import Paragraph
    d = docx.Document(str(path))
    b = _Builder()
    title = d.core_properties.title or None
    for el in d.element.body.iterchildren():
        tag = el.tag.rsplit("}", 1)[-1]
        if tag == "p":
            p = Paragraph(el, d)
            text = p.text.strip()
            if not text:
                continue
            style = (p.style.name if p.style is not None else "") or ""
            runs = [r for r in p.runs if r.text.strip()]
            all_bold = bool(runs) and all(r.bold for r in runs)
            if style.startswith("Title"):
                title = title or text
                continue
            if style.startswith("Heading") or (all_bold and len(text) < 100 and not text.endswith(".")):
                b.heading(text)
            elif "List" in style:
                b.para(text, kind="li")
            else:
                b.para(text)
        elif tag == "tbl":
            t = DocxTable(el, d)
            rows = []
            for r in t.rows:
                cells, seen = [], set()
                for c in r.cells:                 # merged cells repeat: keep each once
                    if id(c._tc) in seen:
                        continue
                    seen.add(id(c._tc))
                    cells.append(c.text)
                rows.append(cells)
            b.table(rows)
    return b.done({"title": title}, None)


# ------------------------------------------------------------------------------------------------------------ HTML
class _Html(HTMLParser):
    BLOCK = {"p", "li", "h1", "h2", "h3", "h4", "td", "th", "div", "br", "tr", "pre"}

    def __init__(self, b: _Builder):
        super().__init__(convert_charrefs=True)
        self.b, self.text, self.tag = b, [], None
        self.table: list[list[str]] | None = None
        self.row: list[str] | None = None
        self.skip = 0
        self.title = None

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style"):
            self.skip += 1
        elif tag == "table":
            self._flush()
            self.table = []
        elif tag == "tr" and self.table is not None:
            self.row = []
        elif tag in ("td", "th"):
            self.text = []
        elif tag in ("h1", "h2", "h3", "h4", "p", "li", "title"):
            self._flush()
            self.tag = tag

    def handle_endtag(self, tag):
        if tag in ("script", "style"):
            self.skip = max(0, self.skip - 1)
        elif tag in ("td", "th") and self.row is not None:
            self.row.append(" ".join(self.text))
            self.text = []
        elif tag == "tr" and self.table is not None and self.row is not None:
            self.table.append(self.row)
            self.row = None
        elif tag == "table" and self.table is not None:
            self.b.table(self.table)
            self.table = None
        elif tag in ("h1", "h2", "h3", "h4", "p", "li", "title"):
            self._flush()

    def handle_data(self, data):
        if not self.skip:
            self.text.append(data)

    def _flush(self):
        text = norm(" ".join(self.text))
        self.text = []
        if self.table is not None:
            return
        tag, self.tag = self.tag, None
        if not text:
            return
        if tag == "title":
            self.title = text
        elif tag in ("h1", "h2", "h3", "h4"):
            self.b.heading(text)
        else:
            self.b.para(text, kind="li" if tag == "li" else "p")


def _html(path: Path) -> ParsedDoc:
    b = _Builder()
    h = _Html(b)
    h.feed(path.read_text(encoding="utf-8", errors="replace"))
    h.close()
    h._flush()
    return b.done({"title": h.title}, None)


# ------------------------------------------------------------------------------------------------------ TXT / MD
def _text(path: Path) -> ParsedDoc:
    b = _Builder()
    title = None
    para: list[str] = []
    table: list[list[str]] = []

    def flush():
        if para:
            b.para(" ".join(para))
            para.clear()
        if table:
            b.table(list(table))
            table.clear()

    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        s = line.strip()
        if s.startswith("|") and s.endswith("|") and len(s) > 1:
            if para:
                b.para(" ".join(para))
                para.clear()
            cells = [c.strip() for c in s.strip("|").split("|")]
            if not all(re.fullmatch(r":?-{2,}:?", c) for c in cells if c):     # skip the |---|---| rule
                table.append(cells)
            continue
        if m := re.match(r"^(#{1,4})\s+(.+)$", s):
            flush()
            if len(m.group(1)) == 1 and title is None:
                title = m.group(2)
            b.heading(m.group(2))
        elif re.match(r"^[-*•]\s+", s):
            flush()
            b.para(re.sub(r"^[-*•]\s+", "", s), kind="li")
        elif not s:
            flush()
        else:
            if table:
                flush()
            para.append(s)
    flush()
    return b.done({"title": title}, None)


def parse_generic(path: Path) -> ParsedDoc:
    suf = path.suffix.lower()
    if suf == ".pdf":
        return _pdf(path)
    if suf == ".docx":
        return _docx(path)
    if suf in (".html", ".htm"):
        return _html(path)
    if suf in (".txt", ".md"):
        return _text(path)
    raise ValueError(f"Unsupported file type {suf}. Supported: {', '.join(SUPPORTED)}")
