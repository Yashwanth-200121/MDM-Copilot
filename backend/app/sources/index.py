"""Changes to the live SOP index (Qdrant + Neo4j), shared by the ingest CLI and the SOP-library worker.

Every operation is safe to run while people are chatting:
  publish()    one document version in: its chunks are written before the old ones are removed (no gap), then the
               graph, version chain, rule facts and keyword statistics are brought up to date
  unpublish()  one document version out, and the version it had replaced (if any) comes back
  finish()     the corpus-wide steps after any change; bumps the index version the API watches (app/sources/live.py)

Corpus-wide steps, and why they run after every change:
  normalize_versions  one effective version per SOP: a newer effective upload supersedes the older one (marked
                      auto_superseded, so removing the upload brings the older one back)
  rebuild_rules       approval rules / document and field requirements are re-extracted from the tables of ALL
                      effective, verified SOPs in the graph, not only the files just loaded; a document whose tables
                      do not fit the extractor leaves the previous rules in place instead of breaking them
  refresh_keywords    BM25 weights depend on the average passage length of the whole corpus; recomputed over all
                      passages and rewritten (local computation, no API calls), so old and new passages score alike
"""
from __future__ import annotations

import logging
import re
import time

from psycopg.types.json import Jsonb

from app.db.pg import connect
from app.kg.extract import extract_all
from app.rag import sparse
from app.stores import neo4j_store as ns
from app.stores import qdrant_store as qs

log = logging.getLogger(__name__)


def embed_text(c: dict) -> str:
    return f"{c['context_prefix']}\n\n{c['content']}"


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


def vkey(version) -> tuple:
    return tuple(int(x) for x in re.findall(r"\d+", str(version))) or (0,)


def embed_rows(rows, step=None) -> tuple[dict[str, list[float]], str | None]:
    """Dense vectors for a document's chunks ({} and a reason when embeddings are off or fail)."""
    from app.config import get_settings
    if not get_settings().embeddings_configured:
        return {}, "Meaning-based search is off (no embedding key), so this document is found by keywords only."
    from app.rag.embed import BudgetExceeded, embed_texts
    try:
        with connect() as conn:
            vecs = embed_texts([embed_text(c) for c in rows.chunks], conn=conn)
        return {c["chunk_id"]: v for c, v in zip(rows.chunks, vecs)}, None
    except BudgetExceeded as e:
        return {}, f"Embedding budget reached ({e}); found by keywords until `ingest.run --embed-only` is run."
    except Exception as e:  # a provider outage must not lose the upload: keyword search still works
        log.warning("embedding failed: %s", e)
        return {}, "The embedding service did not answer, so this document is found by keywords only for now."


def publish(rows, dense: dict[str, list[float]] | None = None) -> dict:
    """Write one parsed document version (chunker Rows) to Qdrant and Neo4j. Call finish() afterwards."""
    qs.ensure_collection(_dims())
    key = rows.document["doc_key"]
    texts = [embed_text(c) for c in rows.chunks]
    avgdl = _avgdl() or sparse.avg_len(texts)
    removed = qs.replace_doc(key, [{"chunk_id": c["chunk_id"], "payload": chunk_payload(rows, c),
                                    "sparse": sparse.doc_vector(t, avgdl), "dense": (dense or {}).get(c["chunk_id"])}
                                   for c, t in zip(rows.chunks, texts)])
    ns.ensure_schema()
    ns.load_document(rows)
    return {"chunks": len(rows.chunks), "replaced_old_chunks": removed}


def unpublish(doc_key: str) -> None:
    qs.delete_doc(doc_key)
    ns.delete_document(doc_key)


def finish(reason: str, rebuild: bool = True, force_keywords: bool = False) -> dict:
    out = {"versions": normalize_versions(), "xrefs": ns.link_corpus()}
    if rebuild:
        out["rules"] = rebuild_rules()
    out["keywords"] = refresh_keywords(force_keywords)
    out["index_version"] = bump_version(reason)
    return out


def normalize_versions() -> list[str]:
    changes = []
    by_id: dict[str, list[dict]] = {}
    for d in ns.documents():
        by_id.setdefault(d["doc_id"], []).append(d)
    for doc_id, docs in by_id.items():
        eff = sorted((d for d in docs if d["status"] == "effective"), key=lambda d: vkey(d["version"]))
        for d in eff[:-1]:
            _set_status(d["doc_key"], "superseded", auto=True)
            changes.append(f"{d['doc_key']} superseded by {eff[-1]['doc_key']}")
        if not eff:
            auto = sorted((d for d in docs if d.get("auto_superseded")), key=lambda d: vkey(d["version"]))
            if auto:
                _set_status(auto[-1]["doc_key"], "effective", auto=False)
                changes.append(f"{auto[-1]['doc_key']} is effective again")
    return changes


def _set_status(doc_key: str, status: str, auto: bool) -> None:
    ns.set_document(doc_key, status=status, auto_superseded=auto)
    qs.set_doc_payload(doc_key, {"status": status})


def rebuild_rules() -> dict:
    try:
        kg = extract_all(ns.effective_tables())
    except Exception as e:
        log.warning("rule facts not rebuilt, previous ones kept: %s", e)
        return {"kept_previous": True, "reason": str(e)[:300]}
    return ns.load_kg(kg)


DRIFT = 0.02


def refresh_keywords(force: bool = False) -> dict:
    """Keep BM25 weights consistent. Every passage is written with the stored corpus average length (avgdl), so
    old and new passages always score on the same scale. Only when the real average has drifted more than 2% from
    the stored one (many documents added or removed) are all passages re-weighted with the new average; one upload
    rarely moves it that much, so it usually costs a single scan."""
    t0 = time.time()
    texts = qs.all_texts()
    if not texts:
        return {"chunks": 0}
    real = sparse.avg_len([t for _, t in texts])
    stored = _avgdl()
    if not force and stored and abs(real - stored) / stored <= DRIFT:
        return {"chunks": len(texts), "avgdl": round(stored, 2), "drift": round(abs(real - stored) / stored, 4),
                "rewritten": 0, "seconds": round(time.time() - t0, 2)}
    qs.set_sparse({cid: sparse.doc_vector(t, real) for cid, t in texts})
    with connect() as conn:
        conn.execute("""INSERT INTO app_meta (key, value) VALUES ('bm25', %s)
                        ON CONFLICT (key) DO UPDATE SET value=EXCLUDED.value""", (Jsonb({"avgdl": real}),))
    return {"chunks": len(texts), "avgdl": round(real, 2), "rewritten": len(texts), "seconds": round(time.time() - t0, 2)}


def bump_version(reason: str) -> int:
    with connect() as conn:
        row = conn.execute("""INSERT INTO app_meta (key, value) VALUES ('sop_index', %s)
                              ON CONFLICT (key) DO UPDATE SET value = jsonb_build_object(
                                'version', coalesce((app_meta.value->>'version')::int, 0) + 1,
                                'at', EXCLUDED.value->'at', 'reason', EXCLUDED.value->'reason')
                              RETURNING value->>'version'""",
                           (Jsonb({"version": 1, "at": time.strftime("%Y-%m-%dT%H:%M:%S"), "reason": reason[:200]}),)).fetchone()
    return int(row[0])


def _avgdl() -> float | None:
    with connect() as conn:
        row = conn.execute("SELECT value->>'avgdl' FROM app_meta WHERE key='bm25'").fetchone()
    return float(row[0]) if row and row[0] else None


def _dims() -> int:
    from app.config import get_settings
    return get_settings().embed_dimensions
