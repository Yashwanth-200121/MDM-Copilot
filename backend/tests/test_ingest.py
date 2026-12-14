"""Ingestion tests: every source file parses exactly to its ground truth, chunks are well formed, and the KG agrees
with the generator's reading of the SOPs (the same rules the mock CR data was built from)."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

from app.config import REPO_ROOT
from app.rag.ingest.chunker import build_rows, show_marks
from app.rag.ingest.run import file_sha, parse_cached
from app.rag.ingest.verify import SOURCES, verify

FILES = sorted(p for p in SOURCES.glob("*.*") if p.suffix in (".pdf", ".docx"))


@pytest.fixture(scope="module")
def parsed():
    return {f.name: parse_cached(f, file_sha(f)) for f in FILES}


def test_corpus_present():
    assert len(FILES) == 13


@pytest.mark.parametrize("name", [f.name for f in FILES])
def test_parse_matches_truth(parsed, name):
    rep = verify(parsed[name])
    assert rep.ok, rep.errors[:5]
    assert not rep.warnings, rep.warnings[:5]


def test_multipage_table_stitched(parsed):
    t = parsed["SOP-MDM-005_v3.1.pdf"].tables["4-1"]
    assert len(t.rows) == 24 and t.page_start < t.page_end
    assert t.header[3] == "Approval steps (in sequence after submission) › 1. Approver (HOD)"
    assert set(t.footnotes) == {"a", "b", "c", "d", "e"}


def test_superseded_flagged(parsed):
    d = parsed["SOP-MDM-005_v2.0.pdf"]
    assert d.meta["status"] == "superseded"
    rows = build_rows(d, file_name="x", file_sha256="y")
    assert all(c["context_prefix"].startswith("[SUPERSEDED]") for c in rows.chunks)


def test_chunks(parsed):
    rows = build_rows(parsed["SOP-MDM-005_v3.1.pdf"], file_name="x", file_sha256="y")
    ids = [c["chunk_id"] for c in rows.chunks]
    assert len(ids) == len(set(ids))
    groups = [c for c in rows.chunks if c["kind"] == "table_rows" and c["table_id"].endswith("T4-1")]
    assert sum(c["row_end"] - c["row_start"] + 1 for c in groups) == 24
    for c in groups:                                   # every group repeats the full header
        assert "1. Approver (HOD)" in c["content"] and "5. Uploader (MDM)" in c["content"]
    name_row = next(c for c in rows.chunks if c["kind"] == "table_row" and "Legal name change" in c["content"])
    assert "[d]" in name_row["content"] and "NOT a name change" in name_row["content"]   # footnote travels with row
    assert all(c["token_count"] <= 900 for c in rows.chunks)


def test_show_marks():
    assert show_marks("Yes^(d)") == "Yes [d]"


def test_kg_matches_generator_rules(parsed):
    """The KG (built from the parsed PDFs) must equal the generator's rules (built from ground truth)."""
    from app.kg.extract import approval_rules, effective_tables
    sys.path.insert(0, str(REPO_ROOT / "tools" / "gen"))
    try:
        from approval_rules import load_rules
    finally:
        sys.path.pop(0)
    all_rows = [build_rows(d, file_name=n, file_sha256="x") for n, d in parsed.items()]
    kg = approval_rules(effective_tables(all_rows))
    gen = load_rules()
    assert len(kg) == len(gen)
    for k, g in zip(kg, gen):
        assert k["change_type"] == g.change_type
        assert set(k["vendor_types"]) == g.vendor_types
        assert (k["min_spend_inr"], k["max_spend_inr"]) == (g.min_spend, g.max_spend)
        assert k["permitted"] == g.permitted
        assert [(s["step_no"], s["role"], s["level"]) for s in k["steps"]] == g.steps
        assert {s["step_no"] for s in k["steps"] if not s["delegable"]} == g.non_delegable_steps


def test_bm25_tokens():
    from app.rag.sparse import query_vector, tokenize
    assert "4-1" in tokenize("See Table 4-1 footnote d")
    assert len(set(tokenize("approvals approved approval"))) == 1
    idx, val = query_vector("bank bank details")
    assert len(idx) == 2 and val == [1.0, 1.0]
