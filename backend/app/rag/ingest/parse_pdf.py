"""PDF -> ParsedDoc (PyMuPDF).

Handles: running header/footer removal, numbered heading detection by font, paragraphs/bullets/numbered lists,
note boxes (single-cell tables), table captions, multi-page tables (repeated header rows dropped, continuation rows
merged, vertically merged cells filled down), superscript footnote markers, footnotes under tables and words that were
broken across lines inside narrow table cells.
"""
from __future__ import annotations

import re
from collections import Counter
from pathlib import Path

import pymupdf

from app.rag.ingest.model import CAPTION_RE, HEADING_RE, Block, ParsedDoc, Section, Table, norm

SUP, ITALIC, BOLD = 1, 2, 16
WATERMARK_SIZE = 30.0
WORD_RE = re.compile(r"[A-Za-z]+")


# ----------------------------------------------------------------------------------------------- text helpers

class Joiner:
    """Join wrapped lines; glue fragments of a word that a narrow cell broke ('Delegatio' + 'n')."""

    def __init__(self, vocab: set[str]):
        self.vocab = vocab
        self.spans_cache: dict[int, list] = {}

    def split_word(self, left: str, right: str) -> bool:
        """Was left|right one token broken at a line end? Uses the prose vocabulary (fragments only occur in cells)."""
        lw = WORD_RE.findall(left)
        rw = WORD_RE.findall(right)
        if not lw or not rw or not left[-1:].isalpha() or not right[:1].isalpha():
            return bool(re.search(r"[\w{}\[\]$^]$", left)) and bool(re.match(r"^[\w{}\[\]$^]", right))
        a, b = lw[-1].lower(), rw[0].lower()
        if (a + b) in self.vocab:
            return True
        return a not in self.vocab and b not in self.vocab

    def join(self, lines: list[str], full: list[bool] | None = None) -> str:
        out = ""
        prev_full = False
        for i, ln in enumerate(lines):
            ln = ln.strip()
            if not ln:
                continue
            if not out:
                out = ln
                if full is not None:
                    prev_full = full[i]
                continue
            a = WORD_RE.search(out[::-1])
            b = WORD_RE.match(ln)
            if full is not None and prev_full and a and b and out[-1].isalpha() and ln[0].islower():
                glued = (a.group(0)[::-1] + b.group(0)).lower()
                if glued in self.vocab:
                    out += ln
                    prev_full = full[i]
                    continue
            if full is not None:
                prev_full = full[i]
            if a and b and out[-1].isalpha() and ln[0].isalpha():
                left = a.group(0)[::-1]
                right = b.group(0)
                glued = (left + right).lower()
                if full is None and glued in self.vocab and (left.lower() not in self.vocab or right.lower() not in self.vocab):
                    out += ln
                    continue
            if out.endswith("-") and ln[:1].islower():
                out = out[:-1] + ln
                continue
            out += " " + ln
        return out


def is_sup(s: dict, line_max: float) -> bool:
    t = s["text"].strip()
    return bool(t) and (bool(s["flags"] & SUP) or (s["size"] < 0.85 * line_max and len(t) <= 3))


def span_text(spans: list[dict]) -> str:
    out = []
    mx = max((s["size"] for s in spans), default=0)
    for s in spans:
        t = s["text"]
        if is_sup(s, mx):
            out.append(f"^({t.strip()})")
        else:
            out.append(t)
    return "".join(out)


def build_vocab(doc) -> set[str]:
    words = Counter()
    for page in doc:
        for w in page.get_text("words"):
            for m in WORD_RE.findall(w[4]):
                words[m.lower()] += 1
    # keep words seen at least twice or long ones (fragments like 'delegatio' appear once or twice too, but rarely as both)
    return {w for w, c in words.items() if len(w) >= 2}


# ----------------------------------------------------------------------------------------------- page items

def _inside(b, box, pad=1.5):
    cx, cy = (b[0] + b[2]) / 2, (b[1] + b[3]) / 2
    return box[0] - pad <= cx <= box[2] + pad and box[1] - pad <= cy <= box[3] + pad


def page_lines(page, exclude_boxes, top, bottom):
    out = []
    for blk in page.get_text("dict")["blocks"]:
        for ln in blk.get("lines", []):
            spans = [s for s in ln["spans"] if (s["text"].strip() or s["text"] == " ") and s["size"] < WATERMARK_SIZE]
            if not spans:
                continue
            bb = (min(s["bbox"][0] for s in spans), min(s["bbox"][1] for s in spans),
                  max(s["bbox"][2] for s in spans), max(s["bbox"][3] for s in spans))
            if bb[3] < top or bb[1] > bottom:
                continue
            if any(_inside(bb, box) for box in exclude_boxes):
                continue
            main = max(spans, key=lambda s: len(s["text"].strip()))
            out.append({"y0": bb[1], "y1": bb[3], "x0": bb[0], "text": span_text(spans), "size": main["size"],
                        "bold": bool(main["flags"] & BOLD), "italic": bool(main["flags"] & ITALIC),
                        "first_sup": is_sup(spans[0], max(s["size"] for s in spans)), "spans": spans})
    out.sort(key=lambda l: (round(l["y0"], 1), l["x0"]))
    # merge spans of the same visual line (bullet glyph + text are separate lines in some outputs)
    merged = []
    for l in out:
        if merged and abs(merged[-1]["y0"] - l["y0"]) < 1.0 and l["x0"] > merged[-1]["x0"]:
            merged[-1]["text"] += l["text"]
            merged[-1]["spans"] += l["spans"]
            continue
        merged.append(l)
    return merged


def cell_text(page_dict_spans, bbox, joiner: Joiner) -> tuple[str, bool]:
    lines: dict[float, list] = {}
    bold_all = True
    for s in page_dict_spans:
        if not s["text"].strip() or s["size"] >= WATERMARK_SIZE:
            continue
        if not _inside(s["bbox"], bbox, pad=0.5):
            continue
        key = round(s["origin"][1] if not s["flags"] & SUP else s["origin"][1] + 3.8, 0)
        # superscripts sit ~3.8pt above the baseline of their line
        k = next((x for x in lines if abs(x - key) <= 2.0), key)
        lines.setdefault(k, []).append(s)
        if not s["flags"] & BOLD and not s["flags"] & SUP:
            bold_all = False
    ordered = [sorted(v, key=lambda s: s["bbox"][0]) for _, v in sorted(lines.items())]
    texts = [span_text(v).strip() for v in ordered]
    avail = (bbox[2] - bbox[0]) - 5.0
    out = ""
    for i, (t, v) in enumerate(zip(texts, ordered)):
        if not t:
            continue
        if not out:
            out = t
            continue
        prev_full = bbox[2] - max(s["bbox"][2] for s in ordered[i - 1]) < 9.0
        size = max(s["size"] for s in v)
        last_tok, first_tok = out.split(" ")[-1], t.split(" ")[0]
        bold = bool(v[0]["flags"] & BOLD)
        w = pymupdf.get_text_length(last_tok + first_tok, fontname="hebo" if bold else "helv", fontsize=size)
        if prev_full and w > 0.85 * avail and not first_tok[:1].isupper() and not t.startswith("^(") \
                and joiner.split_word(last_tok, first_tok):
            out += t
        elif out.endswith("-") and t[:1].islower() and prev_full:
            out = out[:-1] + t if False else out + t
        else:
            out += " " + t
    return out, bold_all and bool(lines)


def page_spans(page):
    spans = []
    for blk in page.get_text("dict")["blocks"]:
        for ln in blk.get("lines", []):
            spans.extend(ln["spans"])
    return spans


def extract_table(page, t, joiner):
    spans = joiner.spans_cache.setdefault(page.number, page_spans(page))
    grid, bold_rows = [], []
    for row in t.rows:
        r, bold = [], []
        for cb in row.cells:
            if cb is None:
                r.append(None)
                continue
            txt, b = cell_text(spans, cb, joiner)
            r.append(txt)
            bold.append(b or not txt)
        grid.append(r)
        bold_rows.append(all(bold) and any(x for x in r if x))
    n_header = 0
    for b in bold_rows:
        if not b:
            break
        n_header += 1
    return grid[:n_header], grid[n_header:]


# ----------------------------------------------------------------------------------------------- table detection

class _Row:
    def __init__(self, cells):
        self.cells = cells


class _PlumberTable:
    """Adapter giving a pdfplumber table the attributes used here (bbox, rows[].cells, row_count, col_count)."""

    def __init__(self, t):
        self.bbox = t.bbox
        self.rows = [_Row(list(r.cells)) for r in t.rows]
        self.row_count = len(self.rows)
        self.col_count = max((len(r.cells) for r in self.rows), default=0)


def detect_tables(page, path) -> list:
    """PyMuPDF table finder; if it reports an empty phantom table (rotated watermark text confuses it), fall back to
    pdfplumber's ruling-line detection for that page."""
    found = page.find_tables().tables

    def plausible(t) -> bool:
        # real tables here have >= 2 columns, or are 1x1 note boxes; a 1-column multi-row "table" is a phantom
        if t.col_count == 1 and t.row_count > 1:
            return False
        return any((c or "").strip() for r in t.extract() for c in r)

    if all(plausible(t) for t in found):
        return found
    import pdfplumber
    with pdfplumber.open(path) as pdf:
        pp = pdf.pages[page.number]
        return [_PlumberTable(t) for t in pp.find_tables({"vertical_strategy": "lines", "horizontal_strategy": "lines"})]


# ----------------------------------------------------------------------------------------------- main

def heading_level(size: float) -> int:
    return 1 if size >= 12.5 else 2 if size >= 10.5 else 3


def parse_pdf(path: Path) -> ParsedDoc:
    doc = pymupdf.open(path)
    H = doc[0].rect.height
    top, bottom = 50.0, H - 45.0        # running header line at 16 mm, footer line at 15 mm
    page_tables = {pno: detect_tables(doc[pno], path) for pno in range(len(doc))}
    page_text = {pno: page_lines(doc[pno], [t.bbox for t in page_tables[pno]], top, bottom) for pno in range(1, len(doc))}
    vocab = {w.lower() for ls in page_text.values() for l in ls for w in WORD_RE.findall(re.sub(r"\^\([^)]*\)", " ", l["text"]))}
    joiner = Joiner(vocab)

    meta = cover_meta(doc[0], joiner)
    front: list[Block] = []
    front_tables: list[Table] = []
    sections: list[Section] = []
    tables: dict[str, Table] = {}
    cur: Section | None = None
    pending_caption: tuple[str, str] | None = None
    open_table: Table | None = None
    last_footnote: tuple[Table, str] | None = None
    para: dict | None = None          # {"block": Block, "lines": [...], "y1": float, "page": int}

    def flush_para():
        nonlocal para
        if para:
            b = para["block"]
            if b.kind in ("p", "note"):
                b.text = joiner.join(para["lines"])
            else:
                b.items[-1] = joiner.join(para["lines"])
            para = None

    def target():
        return cur.blocks if cur else front

    for pno in range(1, len(doc)):          # page 0 = cover
        page = doc[pno]
        pg = pno + 1
        found = page_tables[pno]
        items = [("line", l["y0"], l) for l in page_text[pno]]
        items += [("table", t.bbox[1], t) for t in found if top - 5 <= t.bbox[1] <= bottom]
        items.sort(key=lambda x: x[1])
        first_body_item = True
        for kind, y, obj in items:
            if kind == "table":
                flush_para()
                t = obj
                hdr, body = extract_table(page, t, joiner)
                if t.row_count == 1 and t.col_count == 1:           # note box
                    txt = (hdr + body)[0][0] or ""
                    label, _, rest = txt.partition(":")
                    target().append(Block("note", text=rest.strip(), label=label.strip(), page=pg))
                    first_body_item = False
                    continue
                cont = (open_table is not None and pending_caption is None and first_body_item
                        and t.col_count == open_table.n_cols)
                if cont:
                    # drop repeated header rows; merge a row split across the page break
                    if hdr and [norm(x) for x in hdr[0]] == [norm(x) for x in open_table.header_rows[0]]:
                        pass
                    elif hdr:
                        body = hdr + body
                    if body and open_table.rows and _is_split_row(body[0]):
                        prev = open_table.rows[-1]
                        prev[:] = [joiner.join([p or "", (c or "")]) if c else p for p, c in zip(prev, body[0])]
                        body = body[1:]
                    _append_rows(open_table, body)
                    open_table.page_end = pg
                    last_footnote = None
                elif pending_caption:
                    num, cap = pending_caption
                    tb = Table(num, cap, hdr, [], page_start=pg, page_end=pg, section=cur.number if cur else None)
                    _append_rows(tb, body)
                    tables[num] = tb
                    target().append(Block("table", table=num, page=pg))
                    open_table = tb
                    pending_caption = None
                    last_footnote = None
                else:                                             # uncaptioned table (front matter)
                    tb = Table(f"front-{len(front_tables) + 1}", "", hdr, [], page_start=pg, page_end=pg)
                    _append_rows(tb, body)
                    front_tables.append(tb)
                    open_table = None
                first_body_item = False
                continue

            l = obj
            text = l["text"].strip()
            if not text:
                continue
            # footnotes under a table: italic, start with a superscript marker
            if l["italic"] and l["size"] < 8.5 and open_table is not None:
                m = re.match(r"^\^\(([^)]+)\)\s*(.*)$", text)
                if m and l["first_sup"]:
                    open_table.footnotes[m.group(1)] = m.group(2).strip()
                    last_footnote = (open_table, m.group(1))
                    first_body_item = False
                    continue
                if last_footnote:
                    tb, mk = last_footnote
                    tb.footnotes[mk] = joiner.join([tb.footnotes[mk], text])
                    continue
            mcap = CAPTION_RE.match(text)
            if l["bold"] and mcap and l["size"] < 9.6:
                flush_para()
                pending_caption = (mcap.group("num"), mcap.group("cap").strip())
                first_body_item = False
                continue
            mh = HEADING_RE.match(text)
            if l["bold"] and l["size"] >= 9.6:
                flush_para()
                level = heading_level(l["size"])
                if mh:
                    cur = Section(mh.group("num"), mh.group("title").strip(), level, page_start=pg, page_end=pg)
                    sections.append(cur)
                    open_table = None
                elif cur and cur.blocks == [] and cur.page_start == pg and level == cur.level:
                    cur.title = joiner.join([cur.title, text])      # wrapped heading
                else:
                    front.append(Block("p", text=text, page=pg))     # unnumbered heading in front matter
                first_body_item = False
                continue
            # lists and paragraphs
            open_table = open_table if not first_body_item else open_table
            last_footnote = None
            bullet = re.match(r"^•\s*(.*)$", text)
            numbered = re.match(r"^(\d+)\.\s+(.*)$", text)
            indent = l["x0"] - 50.0
            if bullet or (numbered and indent > 2):
                flush_para()
                kind_ = "bullets" if bullet else "numbered"
                body = (bullet or numbered).group(1 if bullet else 2)
                tgt = target()
                if tgt and tgt[-1].kind == kind_ and (not para) and _list_continues(tgt[-1], kind_, numbered):
                    tgt[-1].items.append(body)
                    blk = tgt[-1]
                else:
                    blk = Block(kind_, items=[body], page=pg)
                    tgt.append(blk)
                para = {"block": blk, "lines": [body], "y1": l["y1"], "page": pg}
                first_body_item = False
                continue
            if para and para["block"].kind in ("bullets", "numbered") and indent > 8 and \
                    ((para["page"] == pg and l["y0"] - para["y1"] < 5) or (para["page"] != pg and first_body_item)):
                para["page"] = pg
                first_body_item = False
                para["lines"].append(text)
                para["y1"] = l["y1"]
                continue
            if para and para["block"].kind == "p":
                same_page_gap = para["page"] == pg and l["y0"] - para["y1"] < 4.6
                cross_page = para["page"] != pg and first_body_item and not re.search(r"[.:;?!)]$", para["lines"][-1])
                if same_page_gap or cross_page:
                    para["lines"].append(text)
                    para["y1"], para["page"] = l["y1"], pg
                    first_body_item = False
                    continue
            mnote = re.match(r"^(Note|Caution|Important):\s*(.*)$", text)
            if mnote and l["spans"][0]["flags"] & BOLD:
                flush_para()
                blk = Block("note", label=mnote.group(1), page=pg)
                target().append(blk)
                para = {"block": blk, "lines": [mnote.group(2)], "y1": l["y1"], "page": pg}
                first_body_item = False
                continue
            if para and para["block"].kind == "note" and para["page"] == pg and l["y0"] - para["y1"] < 4.6:
                para["lines"].append(text)
                para["y1"] = l["y1"]
                continue
            flush_para()
            blk = Block("p", page=pg)
            target().append(blk)
            para = {"block": blk, "lines": [text], "y1": l["y1"], "page": pg}
            if cur:
                cur.page_end = pg
            first_body_item = False
        if cur:
            cur.page_end = max(cur.page_end or pg, pg)
    flush_para()
    _fill_down(tables)
    meta["page_count"] = len(doc)
    meta.update(front_meta(front_tables))
    return ParsedDoc(meta, front, front_tables, sections, tables, len(doc))


def _list_continues(blk: Block, kind: str, numbered) -> bool:
    if kind == "bullets":
        return True
    return numbered is not None and int(numbered.group(1)) == len(blk.items) + 1


def _is_split_row(row: list[str | None]) -> bool:
    return bool(row) and (row[0] == "" or row[0] is None and len(row) > 1 and row[1] == "") and any(c for c in row)


def _append_rows(tb: Table, rows):
    for r in rows:
        tb.rows.append(list(r))


def _fill_down(tables: dict[str, Table]):
    for tb in tables.values():
        for i, r in enumerate(tb.rows):
            for c, v in enumerate(r):
                if v is None:
                    r[c] = tb.rows[i - 1][c] if i else ""


# ----------------------------------------------------------------------------------------------- metadata

def cover_meta(page, joiner) -> dict:
    lines = page_lines(page, [], 0, page.rect.height)
    text = "\n".join(l["text"] for l in lines)
    big = [l for l in lines if l["size"] >= 18]
    meta = {"title": joiner.join([l["text"] for l in big])}
    if m := re.search(r"\b((?:SOP|WI)-MDM-\d{3})\b", text):
        meta["doc_id"] = m.group(1)
    if m := re.search(r"Version\s+([\d.]+)", text):
        meta["version"] = m.group(1)
    if m := re.search(r"Effective\s+(\d{4}-\d{2}-\d{2})", text):
        meta["effective_date"] = m.group(1)
    if m := re.search(r"·\s*((?:SOP|WI)-MDM-\d{3})", text):
        pass
    dt = re.search(r"^(Standard Operating Procedure|Policy|Standard|Work Instruction)\s+·", text, re.M)
    meta["doc_type"] = dt.group(1) if dt else None
    meta["status"] = "superseded" if "SUPERSEDED" in text else "effective"
    found = page.find_tables().tables
    for t in found:
        for row in t.extract():
            if row and len(row) >= 2 and row[0]:
                k = norm(row[0]).lower()
                if k in ("document owner", "classification", "applies to", "supersedes"):
                    meta[k.replace(" ", "_")] = norm(row[1])
    return meta


def front_meta(front_tables: list[Table]) -> dict:
    out = {}
    for tb in front_tables:
        hdr = [norm(h) for h in (tb.header_rows[0] if tb.header_rows else [])]
        if hdr[:2] == ["Action", "Name"]:
            out["approval"] = [dict(zip(["action", "name", "designation", "date", "signature"], r)) for r in tb.rows]
            appr = [a for a in out["approval"] if a["action"] == "Approved by"]
            out["approved_by"] = "; ".join(f"{a['name']} ({a['designation']})" for a in appr)
        elif hdr[:2] == ["Version", "Date"]:
            out["revision_history"] = [dict(zip(["version", "date", "author", "change"], r)) for r in tb.rows]
    return out
