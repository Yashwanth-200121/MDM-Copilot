"""SOP retrieval (ARCHITECTURE.md §6.2): analyse -> Qdrant hybrid (BM25 ∥ dense, RRF in Qdrant) -> rerank ->
Neo4j cross-reference expansion -> token-capped context pack with S1..Sn labels.

CLI: python -m app.rag.retrieve "who approves a bank change above 50 lakh?"
"""
from __future__ import annotations

import sys
import time
from dataclasses import asdict, dataclass, field

from app.config import get_settings
from app.rag import rerank as rr
from app.rag import sparse
from app.rag.synonyms import QueryInfo, analyse
from app.stores import qdrant_store as qs

TOP_FUSED = 30
TOP_FINAL = 8
EXPAND_FROM = 6
MAX_CONTEXT_TOKENS = 3000


@dataclass
class Passage:
    source_id: str
    chunk_id: str
    doc_id: str
    version: str
    doc_title: str
    status: str
    kind: str
    section: str | None
    table: str | None
    pages: str
    context_prefix: str
    content: str
    score: float
    table_id: str | None = None
    row_start: int | None = None
    row_end: int | None = None
    rerank: float | None = None
    via: str | None = None          # "xref §5.3" when added by graph expansion

    def label(self) -> str:
        return f"[{self.source_id}] {self.context_prefix}"


@dataclass
class Retrieval:
    query: str
    info: dict
    passages: list[Passage] = field(default_factory=list)
    abstain: bool = False
    legs: list[str] = field(default_factory=list)
    reranked: bool = False
    timings_ms: dict = field(default_factory=dict)

    def as_dict(self) -> dict:
        return {**asdict(self), "passages": [asdict(p) for p in self.passages]}


def _embed_query(text: str) -> list[float] | None:
    if not get_settings().embeddings_configured:
        return None
    from app.db.pg import connect
    from app.rag.embed import embed_texts
    try:
        with connect() as conn:
            return embed_texts([text], conn=conn)[0].tolist()
    except Exception:  # embedding outage -> keyword-only search, still answers
        return None


def _passage(p: dict, score: float) -> Passage:
    pages = f"{p.get('page_start')}" if p.get("page_start") == p.get("page_end") else f"{p.get('page_start')}–{p.get('page_end')}"
    sec = f"{p['section_number']} {p['section_title']}" if p.get("section_number") else None
    tab = f"Table {p['table_number']}" if p.get("table_number") else None
    return Passage("", p["chunk_id"], p["doc_id"], p["version"], p["doc_title"], p["status"], p["kind"], sec, tab,
                   pages, p["context_prefix"], p["content"], float(score), p.get("table_id"), p.get("row_start"),
                   p.get("row_end"))


def retrieve(query: str, *, role: str = "requester", include_superseded: bool = False, info: QueryInfo | None = None,
             top_k: int = TOP_FINAL, expand: bool = True) -> Retrieval:
    t = {}
    t0 = time.perf_counter()
    info = info or analyse(query)
    dense = _embed_query(query)
    t["embed"] = (time.perf_counter() - t0) * 1000
    flt = qs.build_filter(statuses=("effective", "superseded") if include_superseded else ("effective",),
                          audiences=None if role == "mdm_team" else ["all"], doc_ids=info.doc_ids or None)
    t1 = time.perf_counter()
    hits = qs.hybrid_search(sparse.query_vector(query, info.expanded), dense, flt, limit=TOP_FUSED)
    t["search"] = (time.perf_counter() - t1) * 1000
    out = Retrieval(query, asdict(info), legs=["dense", "bm25"] if dense is not None else ["bm25"])
    if not hits:
        out.abstain = True
        out.timings_ms = t
        return out
    cands = [_passage(h, h["_score"]) for h in hits]
    scores, t["rerank"] = rr.rerank(query, [f"{c.context_prefix}\n{c.content}" for c in cands])
    if scores is not None:
        out.reranked = True
        for c, s in zip(cands, scores):
            c.rerank = s
        cands.sort(key=lambda c: c.rerank, reverse=True)
    picked = _dedupe(cands)[:top_k]
    if expand:
        t2 = time.perf_counter()
        picked += _expand(picked[:EXPAND_FROM], {c.chunk_id for c in picked})
        t["expand"] = (time.perf_counter() - t2) * 1000
    budget, final = MAX_CONTEXT_TOKENS, []
    for c in picked:
        cost = round(len((c.context_prefix + " " + c.content).split()) * 1.33)
        if final and cost > budget:
            continue
        budget -= cost
        final.append(c)
    for i, c in enumerate(final, start=1):
        c.source_id = f"S{i}"
    out.passages = final
    if out.reranked:
        out.abstain = max((c.rerank or 0) for c in final) < get_settings().rag_min_score
    t["total"] = (time.perf_counter() - t0) * 1000
    out.timings_ms = {k: round(v, 1) for k, v in t.items()}
    return out


def _dedupe(cands: list[Passage]) -> list[Passage]:
    """Drop a single-row chunk when the row-group chunk containing it ranks above it (same text twice)."""
    seen_groups: list[tuple[str, int, int]] = []
    out = []
    for c in cands:
        if c.kind == "table_rows":
            p = _rows(c)
            if p:
                seen_groups.append(p)
        elif c.kind == "table_row":
            p = _rows(c)
            if p and any(g[0] == p[0] and g[1] <= p[1] <= g[2] for g in seen_groups):
                continue
        out.append(c)
    return out


def _rows(c: Passage):
    return None if c.row_start is None else (c.table_id, c.row_start, c.row_end)


def _expand(top: list[Passage], have: set[str]) -> list[Passage]:
    from app.kg.query import xref_chunks
    try:
        refs = xref_chunks([c.chunk_id for c in top], limit=3)
    except Exception:  # graph unavailable -> no expansion
        return []
    refs = [r for r in refs if r["chunk_id"] not in have]
    payloads = {p["chunk_id"]: p for p in qs.get_chunks([r["chunk_id"] for r in refs])}
    out = []
    for r in refs:
        p = payloads.get(r["chunk_id"])
        if p and p["status"] == "effective":
            ps = _passage(p, 0.0)
            ps.via = f"cross-reference {r['via']}"
            out.append(ps)
    return out


if __name__ == "__main__":
    import json
    r = retrieve(" ".join(sys.argv[1:]) or "who approves a bank details change above 50 lakh")
    print(json.dumps({"legs": r.legs, "reranked": r.reranked, "abstain": r.abstain, "timings": r.timings_ms,
                      "info": {k: v for k, v in r.info.items() if v}}, ensure_ascii=False))
    for p in r.passages:
        print(f"{p.source_id:4} {p.score:.3f} {p.rerank if p.rerank is not None else '-':>6} {p.context_prefix[:110]}"
              + (f"  <- {p.via}" if p.via else ""))
