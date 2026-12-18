"""Ingest SOP files: parse -> verify against ground truth -> chunk -> Qdrant (BM25 + dense) -> Neo4j (structure + KG).

Usage:
  python -m app.rag.ingest.run                 # all files in data/sop_sources
  python -m app.rag.ingest.run --no-embed      # skip embeddings (e.g. Azure not configured yet)
  python -m app.rag.ingest.run --embed-only    # add dense vectors to Qdrant points that have none
  python -m app.rag.ingest.run --allow-unverified FILE   # load a file that has no / failing ground truth
Parsed documents are cached in data/.parse_cache keyed by file hash (PDF table detection is slow).

Loading only some files is safe: the rule facts are rebuilt from every effective SOP in the graph, and keyword weights
are recomputed over the whole corpus (app/sources/index.py). A running API picks the change up within
INDEX_WATCH_S seconds; no restart. Documents added through the SOP library (upload, SharePoint, ...) are never
removed by a full run of this folder.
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
from app.rag.ingest.verify import SOURCES, parse_any, verify
from app.stores import neo4j_store as ns
from app.stores import qdrant_store as qs
from app.sources import index
from app.sources.index import embed_text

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


def load_qdrant(all_rows, embed: bool) -> dict:
    """Write every parsed document's chunks (dense vectors only when an embedding provider is configured)."""
    qs.ensure_collection(get_settings().embed_dimensions)
    chunks = [(r, c) for r in all_rows for c in r.chunks]
    dense: dict[str, list[float]] = {}
    if embed and chunks:
        from app.rag.embed import embed_texts
        with connect() as conn:
            vecs = embed_texts([embed_text(c) for _, c in chunks], conn=conn)
        dense = {c["chunk_id"]: v for (_, c), v in zip(chunks, vecs)}
    for r in all_rows:
        index.publish(r, dense)
    return qs.counts()


def library_doc_keys() -> set[str]:
    """Document versions that came from the SOP library (upload, SharePoint, ...), not from this folder."""
    with connect() as conn:
        return {k for (k,) in conn.execute("SELECT doc_key FROM source_document WHERE connector_id <> 'sop-folder' "
                                           "AND state <> 'removed' AND doc_key IS NOT NULL")}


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
        rows.document["verified"] = rep.ok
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
    if not a.files and not failed:      # full run: drop versions whose source file is gone (e.g. an SOP was re-issued)
        keep = {r.document["doc_key"] for r in all_rows} | library_doc_keys()
        stale = (qs.doc_keys() | ns.doc_keys()) - keep
        for key in sorted(stale):
            index.unpublish(key)
        if stale:
            print("removed stale versions:", ", ".join(sorted(stale)))
    done = index.finish(f"ingest CLI: {len(all_rows)} file(s)", rebuild=not a.no_kg, force_keywords=not a.files)
    print("versions:", done["versions"] or "no change")
    print("neo4j cross-references:", done["xrefs"])
    if not a.no_kg:
        print("neo4j kg:", done["rules"])
    print("keywords:", done["keywords"], "· index version", done["index_version"])
    q = qs.counts()
    with connect() as conn:
        conn.execute("INSERT INTO app_meta (key, value) VALUES ('sop_ingest', %s) ON CONFLICT (key) DO UPDATE SET value=EXCLUDED.value",
                     (Jsonb({"files": [r.document["file_name"] for r in all_rows], **q,
                             "at": time.strftime("%Y-%m-%dT%H:%M:%S")}),))
    print(f"chunks in Qdrant: {q['chunks']} (embedded {q['embedded']}); rejected files: {failed}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
