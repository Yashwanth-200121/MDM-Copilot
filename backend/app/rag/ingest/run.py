"""Ingest SOP files: parse -> verify against ground truth -> chunk -> Qdrant (BM25 + dense) -> Neo4j (structure + KG).

Usage:
  python -m app.rag.ingest.run                 # all files in data/sop_sources
  python -m app.rag.ingest.run --no-embed      # skip embeddings (e.g. Azure not configured yet)
  python -m app.rag.ingest.run --embed-only    # add dense vectors to Qdrant points that have none
  python -m app.rag.ingest.run --allow-unverified FILE   # load a file that has no / failing ground truth
Parsed documents are cached in data/.parse_cache keyed by file hash (PDF table detection is slow).
"""
from __future__ import annotations

import argparse
import hashlib
import pickle
import sys
import time
from pathlib import Path

from psycopg.types.json import Jsonb

from app.config import REPO_ROOT, get_settings
from app.db.pg import connect, migrate
from app.rag.ingest.chunker import build_rows
from app.kg.extract import effective_tables, extract_all
from app.rag import sparse
from app.rag.ingest.verify import SOURCES, parse_any, verify
from app.stores import neo4j_store as ns
from app.stores import qdrant_store as qs

CACHE = REPO_ROOT / "data" / ".parse_cache"
PARSER_VERSION = "1"


def file_sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def parse_cached(p: Path, digest: str):
    CACHE.mkdir(parents=True, exist_ok=True)
    f = CACHE / f"{p.stem}.{digest[:16]}.v{PARSER_VERSION}.pkl"
    if f.exists():
        return pickle.loads(f.read_bytes())
    parsed = parse_any(p)
    f.write_bytes(pickle.dumps(parsed))
    return parsed


def chunk_payload(rows, c: dict) -> dict:
    d = rows.document
    sec = next((s for s in rows.sections if s["section_id"] == c["section_id"]), None)
    tab = next((t for t in rows.tables if t["table_id"] == c["table_id"]), None)
    return {**c, "doc_id": d["doc_id"], "version": d["version"], "doc_title": d["title"], "status": d["status"],
            "audience": d.get("audience") or "all", "effective_date": str(d.get("effective_date") or ""),
            "file_name": d["file_name"],
            "section_number": sec["number"] if sec else None, "section_title": sec["title"] if sec else None,
            "section_path": sec["path"] if sec else [],
            "table_number": tab["number"] if tab else None, "table_caption": tab["caption"] if tab else None}


def embed_text(c: dict) -> str:
    return f"{c['context_prefix']}\n\n{c['content']}"


def load_qdrant(all_rows, embed: bool) -> dict:
    """Replace every ingested document's chunks in Qdrant (dense vectors only when an embedding provider is configured)."""
    settings = get_settings()
    qs.ensure_collection(settings.embed_dimensions)
    chunks = [(r, c) for r in all_rows for c in r.chunks]
    avgdl = sparse.avg_len([embed_text(c) for _, c in chunks])
    dense: dict[str, list[float]] = {}
    if embed and chunks:
        from app.rag.embed import embed_texts
        with connect() as conn:
            vecs = embed_texts([embed_text(c) for _, c in chunks], conn=conn)
        dense = {c["chunk_id"]: v for (_, c), v in zip(chunks, vecs)}
    for r in all_rows:
        qs.delete_doc(r.document["doc_key"])
    qs.upsert([{"chunk_id": c["chunk_id"], "payload": chunk_payload(r, c), "sparse": sparse.doc_vector(embed_text(c), avgdl),
                "dense": dense.get(c["chunk_id"])} for r, c in chunks])
    with connect() as conn:
        conn.execute("""INSERT INTO app_meta (key, value) VALUES ('bm25', %s)
                        ON CONFLICT (key) DO UPDATE SET value=EXCLUDED.value""", (Jsonb({"avgdl": avgdl}),))
    return qs.counts()


def embed_missing() -> int:
    """Embed Qdrant points without a dense vector, one batch at a time so progress survives a stop."""
    from app.rag.embed import BATCH, embed_texts
    todo = qs.unembedded()
    done = 0
    for i in range(0, len(todo), BATCH):
        part = todo[i:i + BATCH]
        with connect() as conn:
            vecs = embed_texts([embed_text(c) for c in part], conn=conn)
        qs.set_dense({c["chunk_id"]: v for c, v in zip(part, vecs)})
        done += len(part)
    return done


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("files", nargs="*")
    ap.add_argument("--no-embed", action="store_true")
    ap.add_argument("--embed-only", action="store_true")
    ap.add_argument("--no-kg", action="store_true")
    ap.add_argument("--allow-unverified", action="store_true")
    a = ap.parse_args(argv)
    migrate()
    settings = get_settings()
    if a.embed_only:
        if not settings.embeddings_configured:
            print("No embedding provider in .env (Azure OpenAI or OPENAI_API_KEY); nothing embedded")
            return 1
        from app.rag.embed import SPEND, BudgetExceeded
        print(f"embedding with {settings.embed_provider} {settings.embed_model} @ {settings.embed_dimensions}d, "
              f"cap ${settings.embed_budget_usd:.2f}")
        try:
            n = embed_missing()
        except BudgetExceeded as e:
            print("STOPPED:", e, ";", qs.counts())
            return 2
        print(f"embedded {n} chunks; spend {SPEND['tokens']} tokens = ${SPEND['usd']:.4f};", qs.counts())
        return 0
    files = [Path(f) for f in a.files] or sorted(p for p in SOURCES.glob("*.*") if p.suffix in (".pdf", ".docx"))
    failed = 0
    all_rows = []
    for f in files:
        t0 = time.time()
        digest = file_sha(f)
        parsed = parse_cached(f, digest)
        rep = verify(parsed)
        if not rep.ok and not a.allow_unverified:
            failed += 1
            print(f"REJECTED {f.name}: {len(rep.errors)} verification errors, e.g. {rep.errors[:3]}")
            continue
        rows = build_rows(parsed, file_name=f.name, file_sha256=digest)
        all_rows.append(rows)
        kinds = {}
        for c in rows.chunks:
            kinds[c["kind"]] = kinds.get(c["kind"], 0) + 1
        print(f"parsed {f.name:28} {rows.document['status']:10} sections={len(rows.sections):2} tables={len(rows.tables)} "
              f"chunks={kinds} xrefs={len(rows.xrefs)} verify={rep.stats['cells']} ({time.time() - t0:.1f}s)")
    embed = not a.no_embed and settings.embeddings_configured
    if not a.no_embed and not settings.embeddings_configured:
        print("dense embeddings skipped: no embedding provider in .env (keyword search works; run --embed-only later)")
    print("qdrant:", load_qdrant(all_rows, embed))
    ns.ensure_schema()
    if not a.files and not failed:      # full run: drop versions whose source file is gone (e.g. an SOP was re-issued)
        keep = {r.document["doc_key"] for r in all_rows}
        stale = (qs.doc_keys() | ns.doc_keys()) - keep
        for key in sorted(stale):
            qs.delete_doc(key)
            ns.delete_document(key)
        if stale:
            print("removed stale versions:", ", ".join(sorted(stale)))
    for rows in all_rows:
        ns.load_document(rows)
    print("neo4j cross-references:", ns.link_corpus())
    if not a.no_kg:
        print("neo4j kg:", ns.load_kg(extract_all(effective_tables(all_rows))))
    q = qs.counts()
    with connect() as conn:
        conn.execute("INSERT INTO app_meta (key, value) VALUES ('sop_ingest', %s) ON CONFLICT (key) DO UPDATE SET value=EXCLUDED.value",
                     (Jsonb({"files": [r.document["file_name"] for r in all_rows], **q,
                             "at": time.strftime("%Y-%m-%dT%H:%M:%S")}),))
    print(f"chunks in Qdrant: {q['chunks']} (embedded {q['embedded']}); rejected files: {failed}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
