"""Generate the SOP corpus: data/sop_truth/*.yaml  ->  data/sop_sources/*.pdf|docx.

Usage:  python tools/gen/gen_sops.py [DOC_ID ...]
"""
from __future__ import annotations

import sys

from common import OUT_DIR, all_docs, doc_filename, iter_tables, leaf_columns

import render_docx
import render_pdf


def validate(doc):
    for key in ("doc_id", "title", "version", "effective_date", "format", "owner", "classification", "approval",
                "revision_history", "sections"):
        assert key in doc, f"{doc['_path'].name}: missing {key}"
    seen = set()
    for _, t in iter_tables(doc):
        assert t["id"] not in seen, f"{doc['doc_id']}: duplicate table {t['id']}"
        seen.add(t["id"])
        n = leaf_columns(t["header"])
        if t.get("widths"):
            assert len(t["widths"]) == n, f"{doc['doc_id']} {t['id']}: widths {len(t['widths'])} != {n} columns"
        for i, r in enumerate(t["rows"]):
            assert len(r) == n, f"{doc['doc_id']} {t['id']} row {i}: {len(r)} cells != {n}: {r}"
        marks = {f["mark"] for f in t.get("footnotes", []) or []}
        used = {m for r in t["rows"] for v in r for m in __import__("re").findall(r"\^\(([^)]+)\)", str(v))}
        assert used <= marks, f"{doc['doc_id']} {t['id']}: footnote markers without text: {used - marks}"


def main(only: list[str]):
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    for doc in all_docs():
        if only and doc["doc_id"] not in only:
            continue
        validate(doc)
        path = OUT_DIR / doc_filename(doc)
        (render_pdf if doc["format"] == "pdf" else render_docx).render(doc, path)
        print(f"wrote {path.relative_to(OUT_DIR.parents[1])}")


if __name__ == "__main__":
    main(sys.argv[1:])
