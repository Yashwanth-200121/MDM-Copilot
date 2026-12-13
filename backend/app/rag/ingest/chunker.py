"""ParsedDoc -> document / sections / tables / chunks / cross-references (ARCHITECTURE.md §6.1 step 4).
Chunks go to Qdrant; document structure, tables and cross-references go to Neo4j.

Chunk kinds
- prose       section text, 250-600 tokens, never crossing a section; lists and notes kept whole
- table_rows  row groups (<= ~500 tokens, 5-15 rows) as Markdown with the FULL header repeated, caption, and the full
              text of every footnote referenced by those rows
- table_row   one key: value sentence per row (precise row hits for FTS + vector), with referenced footnotes
- front_matter document control: id, version, dates, owner, approvers, supersedes, revision history
Every chunk carries a context_prefix (doc id, version, title, section path, table, row range) that is embedded and
indexed with the content (contextual retrieval).
"""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass

from app.rag.ingest.model import MARK_RE, Block, ParsedDoc, Section, Table, norm

MAX_PROSE_TOKENS = 600
MIN_PROSE_TOKENS = 250
MAX_TABLE_TOKENS = 500
MAX_GROUP_ROWS = 15
SMALL_TABLE_ROWS = 15

XREF_RE = re.compile(
    r"(?P<doc>(?:SOP|WI)-MDM-\d{3})?\s*(?P<ref>§\s?\d+(?:\.\d+)*|Table [A-Z]?-?\d+-\d+(?: footnote [a-z])?|"
    r"Table [A-Z]-\d+(?: footnote [a-z])?)")


def tokens(text: str) -> int:
    return max(1, round(len(text.split()) * 1.33))


def show_marks(text: str) -> str:
    """'Yes^(d)' -> 'Yes [d]' for the text the LLM reads."""
    return MARK_RE.sub(lambda m: f" [{m.group(1)}]", text or "").replace("  ", " ")


def sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:32]


@dataclass
class Rows:
    document: dict
    sections: list[dict]
    tables: list[dict]
    chunks: list[dict]
    xrefs: list[dict]


def doc_key(meta: dict) -> str:
    return f"{meta['doc_id']}@{meta['version']}"


def section_paths(sections: list[Section]) -> dict[str, list[str]]:
    titles = {s.number: f"{s.number} {s.title}" for s in sections}
    out = {}
    for s in sections:
        path, num = [], s.number
        while num:
            if num in titles:
                path.insert(0, titles[num])
            num = num.rsplit(".", 1)[0] if "." in num and not num.startswith("Annexure") else None
        out[s.number] = path
    return out


def build_rows(parsed: ParsedDoc, *, file_name: str, file_sha256: str) -> Rows:
    m = parsed.meta
    key = doc_key(m)
    status = m.get("status", "effective")
    head = f"{'[SUPERSEDED] ' if status == 'superseded' else ''}{m['doc_id']} v{m['version']} {m.get('title', '')}"
    document = {
        "doc_key": key, "doc_id": m["doc_id"], "title": m.get("title"), "doc_type": m.get("doc_type"),
        "version": m["version"], "status": status, "effective_date": m.get("effective_date"),
        "owner": m.get("document_owner"), "approved_by": m.get("approved_by"), "classification": m.get("classification"),
        "audience": "all", "file_name": file_name, "file_sha256": file_sha256, "page_count": parsed.page_count,
    }
    paths = section_paths(parsed.sections)
    sec_rows, chunks, xrefs = [], [], []
    for i, s in enumerate(parsed.sections):
        sid = f"{key}#{s.number}"
        sec_rows.append({"section_id": sid, "doc_key": key, "number": s.number, "title": s.title, "path": paths[s.number],
                         "parent_id": f"{key}#{s.parent}" if s.parent else None, "page_start": s.page_start,
                         "page_end": s.page_end, "ord": i})
    # front matter chunk
    fm = [f"Document {m['doc_id']} “{m.get('title')}”, {m.get('doc_type') or 'document'}, version {m['version']}, "
          f"status {status}, effective {m.get('effective_date')}."]
    if m.get("document_owner"):
        fm.append(f"Owner: {m['document_owner']}.")
    if m.get("approved_by"):
        fm.append(f"Approved by: {m['approved_by']}.")
    if m.get("supersedes"):
        fm.append(f"Supersedes: {m['supersedes']}.")
    if m.get("applies_to"):
        fm.append(f"Applies to: {m['applies_to']}.")
    for r in m.get("revision_history") or []:
        fm.append(f"Revision {r['version']} ({r['date']}, {r['author']}): {r['change']}")
    _add_chunk(chunks, key, None, None, "front_matter", "\n".join(fm), f"{head} › Document control", 1, 1)

    # prose chunks per section
    for s in parsed.sections:
        sid = f"{key}#{s.number}"
        prefix = f"{head} › " + " › ".join(paths[s.number])
        parts: list[tuple[str, Block]] = []
        for b in s.blocks:
            if b.kind == "p":
                parts.append((show_marks(b.text), b))
            elif b.kind == "note":
                parts.append((f"{b.label or 'Note'}: {show_marks(b.text)}", b))
            elif b.kind == "bullets":
                parts.append(("\n".join(f"- {show_marks(x)}" for x in b.items), b))
            elif b.kind == "numbered":
                parts.append(("\n".join(f"{j}. {show_marks(x)}" for j, x in enumerate(b.items, 1)), b))
            elif b.kind == "table" and b.table in parsed.tables:
                t = parsed.tables[b.table]
                parts.append((f"(See Table {t.number}: {t.caption}.)", b))
        buf: list[str] = []
        pages: list[int] = []
        n = 0
        for text, b in parts:
            if buf and tokens("\n".join(buf + [text])) > MAX_PROSE_TOKENS and tokens("\n".join(buf)) >= MIN_PROSE_TOKENS // 2:
                _add_chunk(chunks, key, sid, None, "prose", "\n".join(buf), prefix, _pmin(pages, s), _pmax(pages, s), n=n)
                n += 1
                buf, pages = [], []
            buf.append(text)
            if b.page:
                pages.append(b.page)
        if buf and not all(x.startswith("(See Table") for x in buf):
            _add_chunk(chunks, key, sid, None, "prose", "\n".join(buf), prefix, _pmin(pages, s), _pmax(pages, s), n=n)
        # xrefs
        body = " ".join(t for t, _ in parts)
        for mm in XREF_RE.finditer(body):
            ref = re.sub(r"\s+", " ", mm.group("ref")).replace("§ ", "§")
            to_doc = mm.group("doc") or m["doc_id"]
            if to_doc == m["doc_id"] and ref == f"§{s.number}":
                continue
            xrefs.append({"from_section": sid, "to_doc_id": to_doc, "to_ref": ref, "label": norm(mm.group(0))})

    # tables
    tab_rows = []
    for t in parsed.tables.values():
        tid = f"{key}#T{t.number}"
        sid = f"{key}#{t.section}" if t.section else None
        tab_rows.append({"table_id": tid, "doc_key": key, "section_id": sid, "number": t.number, "caption": t.caption,
                         "page_start": t.page_start, "page_end": t.page_end, "header": t.header,
                         "header_rows": t.header_rows, "rows": t.rows, "footnotes": t.footnotes})
        path = paths.get(t.section, [])
        prefix_base = f"{head} › " + " › ".join(path + [f"Table {t.number}: {t.caption}"])
        _table_chunks(chunks, key, sid, tid, t, prefix_base)
        for r in t.rows:
            for c in r:
                for mm in XREF_RE.finditer(c or ""):
                    if sid:
                        ref = re.sub(r"\s+", " ", mm.group("ref")).replace("§ ", "§")
                        xrefs.append({"from_section": sid, "to_doc_id": mm.group("doc") or m["doc_id"], "to_ref": ref,
                                      "label": norm(mm.group(0))})
    uniq = {(x["from_section"], x["to_doc_id"], x["to_ref"]): x for x in xrefs}
    return Rows(document, sec_rows, tab_rows, chunks, list(uniq.values()))


def _pmin(pages, s):
    return min(pages) if pages else s.page_start


def _pmax(pages, s):
    return max(pages) if pages else s.page_end


def _add_chunk(chunks, key, sid, tid, kind, content, prefix, p0, p1, n=0, r0=None, r1=None):
    cid = f"{key}|{kind}|{(sid or '').split('#')[-1]}|{(tid or '').split('#')[-1]}|{n}"
    chunks.append({"chunk_id": cid, "doc_key": key, "section_id": sid, "table_id": tid, "kind": kind,
                   "content": content.strip(), "context_prefix": prefix, "page_start": p0, "page_end": p1,
                   "row_start": r0, "row_end": r1, "token_count": tokens(prefix + " " + content),
                   "content_hash": sha(prefix + "\n" + content)})


def _md_row(cells):
    return "| " + " | ".join(show_marks(c or "").replace("|", "/").replace("\n", " ") for c in cells) + " |"


def _footnotes_for(t: Table, rows: list[list[str]]) -> list[str]:
    marks = []
    for r in rows:
        for c in r:
            for mm in MARK_RE.finditer(c or ""):
                if mm.group(1) not in marks:
                    marks.append(mm.group(1))
    return [f"[{k}] {t.footnotes[k]}" for k in marks if k in t.footnotes]


def _table_chunks(chunks, key, sid, tid, t: Table, prefix_base):
    header = t.header
    head_md = _md_row(header) + "\n" + "|" + "---|" * len(header)
    n_rows = len(t.rows)
    groups: list[tuple[int, int]] = []
    if n_rows <= SMALL_TABLE_ROWS and tokens(head_md + "\n".join(_md_row(r) for r in t.rows)) <= MAX_TABLE_TOKENS + 150:
        groups = [(0, n_rows)]
    else:
        start = 0
        while start < n_rows:
            end = start
            while end < n_rows and end - start < MAX_GROUP_ROWS:
                trial = head_md + "\n" + "\n".join(_md_row(r) for r in t.rows[start:end + 1])
                if end - start >= 5 and tokens(trial) > MAX_TABLE_TOKENS:
                    break
                end += 1
            groups.append((start, end))
            start = end
    for gi, (a, b) in enumerate(groups):
        rows = t.rows[a:b]
        fns = _footnotes_for(t, rows)
        body = f"Table {t.number}: {t.caption}\n{head_md}\n" + "\n".join(_md_row(r) for r in rows)
        if fns:
            body += "\nFootnotes: " + " ".join(fns)
        prefix = prefix_base + (f" (rows {a + 1}–{b} of {n_rows})" if len(groups) > 1 else "")
        _add_chunk(chunks, key, sid, tid, "table_rows", body, prefix, t.page_start, t.page_end, n=gi, r0=a + 1, r1=b)
    for i, r in enumerate(t.rows):
        pairs = "; ".join(f"{h}: {show_marks(c)}" for h, c in zip(header, r) if (c or "").strip())
        fns = _footnotes_for(t, [r])
        text = f"Table {t.number} row {i + 1} — {pairs}." + (" Footnotes: " + " ".join(fns) if fns else "")
        _add_chunk(chunks, key, sid, tid, "table_row", text, prefix_base + f" (row {i + 1} of {n_rows})",
                   t.page_start, t.page_end, n=i, r0=i + 1, r1=i + 1)
