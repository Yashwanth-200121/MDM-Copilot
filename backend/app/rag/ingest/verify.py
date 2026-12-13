"""Compare a ParsedDoc with its ground truth (data/sop_truth/*.yaml). Parsing bugs are the #1 cause of wrong answers,
so ingestion refuses documents whose tables do not match (ARCHITECTURE.md §6.1 step 3).

Usage: python -m app.rag.ingest.verify [FILE ...]
"""
from __future__ import annotations

import re
import sys
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from pathlib import Path

import yaml

from app.config import REPO_ROOT
from app.rag.ingest.model import ParsedDoc, flatten_header, norm

TRUTH = REPO_ROOT / "data" / "sop_truth"
SOURCES = REPO_ROOT / "data" / "sop_sources"


def tnorm(text) -> str:
    return norm(str(text).replace("**", "")) if text is not None else ""


def truth_header_rows(header: list[list]) -> list[list[str | None]]:
    n_rows = len(header)
    occupied: dict[tuple[int, int], bool] = {}
    cells: list[tuple[int, int, dict]] = []
    for r, row in enumerate(header):
        c = 0
        for cell in row:
            while occupied.get((r, c)):
                c += 1
            cell = {"text": cell} if isinstance(cell, str) else cell
            cs, rs = int(cell.get("colspan", 1)), int(cell.get("rowspan", 1))
            for dr in range(rs):
                for dc in range(cs):
                    occupied[(r + dr, c + dc)] = True
            cells.append((r, c, cell))
            c += cs
    n_cols = max(c for (_, c) in occupied) + 1
    grid: list[list[str | None]] = [[None] * n_cols for _ in range(n_rows)]
    for r, c, cell in cells:
        grid[r][c] = cell["text"]
    return grid


def truth_for(meta: dict) -> dict | None:
    for p in TRUTH.glob("*.yaml"):
        d = yaml.safe_load(p.read_text(encoding="utf-8"))
        if d["doc_id"] == meta.get("doc_id") and str(d["version"]) == str(meta.get("version")):
            return d
    return None


def walk_sections(sections, out=None):
    out = [] if out is None else out
    for s in sections or []:
        out.append(s)
        walk_sections(s.get("sections"), out)
    return out


@dataclass
class Report:
    doc: str
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    stats: dict = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return not self.errors


def verify(parsed: ParsedDoc) -> Report:
    meta = parsed.meta
    rep = Report(f"{meta.get('doc_id')} v{meta.get('version')}")
    truth = truth_for(meta)
    if truth is None:
        rep.errors.append("no ground truth found for doc_id/version")
        return rep
    for k in ("title", "effective_date", "status"):
        if tnorm(truth.get(k)) != tnorm(meta.get(k)):
            rep.errors.append(f"meta {k}: {meta.get(k)!r} != {truth.get(k)!r}")
    t_secs = walk_sections(truth["sections"]) + walk_sections(truth.get("annexures"))
    p_secs = {s.number: s for s in parsed.sections}
    for s in t_secs:
        ps = p_secs.get(str(s["num"]))
        if ps is None:
            rep.errors.append(f"section {s['num']} missing")
        elif tnorm(ps.title) != tnorm(s["title"]):
            rep.errors.append(f"section {s['num']} title {ps.title!r} != {s['title']!r}")
    if len(parsed.sections) != len(t_secs):
        rep.errors.append(f"{len(parsed.sections)} sections parsed, {len(t_secs)} expected")
    # blocks: text similarity per section
    para_total, para_ok = 0, 0
    for s in t_secs:
        ps = p_secs.get(str(s["num"]))
        if ps is None:
            continue
        t_texts = []
        for b in s.get("blocks") or []:
            if "p" in b:
                t_texts.append(("p", tnorm(b["p"])))
            elif "note" in b:
                t_texts.append(("note", tnorm(b["note"])))
            elif "bullets" in b or "numbered" in b:
                for it in b.get("bullets") or b.get("numbered"):
                    t_texts.append(("item", tnorm(it)))
        p_texts = []
        for b in ps.blocks:
            if b.kind in ("p", "note"):
                p_texts.append((b.kind, norm(b.text)))
            elif b.kind in ("bullets", "numbered"):
                p_texts += [("item", norm(i)) for i in b.items]
        for (kind, tt), (pk, pt) in zip(t_texts, p_texts):
            para_total += 1
            ratio = SequenceMatcher(None, tt, pt).ratio()
            if ratio >= 0.97:
                para_ok += 1
            else:
                rep.warnings.append(f"§{s['num']} {kind} text differs ({ratio:.2f}): {pt[:70]!r} vs {tt[:70]!r}")
        if len(t_texts) != len(p_texts):
            rep.errors.append(f"§{s['num']}: {len(p_texts)} text blocks parsed, {len(t_texts)} expected")
    # tables
    t_tables = {str(b["table"]["id"]): b["table"] for s in t_secs for b in (s.get("blocks") or []) if "table" in b}
    cells_total = cells_ok = 0
    for tid, tt in t_tables.items():
        pt = parsed.tables.get(tid)
        if pt is None:
            rep.errors.append(f"table {tid} missing")
            continue
        if tnorm(pt.caption) != tnorm(tt["caption"]):
            rep.errors.append(f"table {tid} caption {pt.caption!r}")
        th = [tnorm(h) for h in flatten_header(truth_header_rows(tt["header"]))]
        ph = [norm(h) for h in pt.header]
        if th != ph:
            rep.errors.append(f"table {tid} header {ph} != {th}")
        if len(pt.rows) != len(tt["rows"]):
            rep.errors.append(f"table {tid}: {len(pt.rows)} rows parsed, {len(tt['rows'])} expected")
        for i, (tr, pr) in enumerate(zip(tt["rows"], pt.rows)):
            for j, (tc, pc) in enumerate(zip(tr, pr)):
                cells_total += 1
                if tnorm(tc) == norm(pc):
                    cells_ok += 1
                else:
                    rep.errors.append(f"table {tid} r{i + 1}c{j + 1}: {norm(pc)!r} != {tnorm(tc)!r}")
        tf = {str(f["mark"]): tnorm(f["text"]) for f in tt.get("footnotes") or []}
        pf = {k: norm(v) for k, v in pt.footnotes.items()}
        if tf != pf:
            missing = set(tf) - set(pf)
            diff = [k for k in tf if k in pf and tf[k] != pf[k]]
            rep.errors.append(f"table {tid} footnotes missing={sorted(missing)} differ={diff}")
    extra = set(parsed.tables) - set(t_tables)
    if extra:
        rep.errors.append(f"unexpected tables {sorted(extra)}")
    rep.stats = {"sections": len(parsed.sections), "tables": len(parsed.tables), "cells": f"{cells_ok}/{cells_total}",
                 "text_blocks": f"{para_ok}/{para_total}"}
    return rep


def parse_any(path: Path) -> ParsedDoc:
    if path.suffix.lower() == ".pdf":
        from app.rag.ingest.parse_pdf import parse_pdf
        return parse_pdf(path)
    from app.rag.ingest.parse_docx import parse_docx
    return parse_docx(path)


if __name__ == "__main__":
    files = [Path(a) for a in sys.argv[1:]] or sorted(SOURCES.glob("*.*"))
    bad = 0
    for f in files:
        r = verify(parse_any(f))
        print(f"{'OK ' if r.ok else 'ERR'} {f.name:28} {r.stats}")
        for e in r.errors[:12]:
            print("     E", e)
        for w in r.warnings[:6]:
            print("     W", w)
        bad += not r.ok
    sys.exit(1 if bad else 0)
