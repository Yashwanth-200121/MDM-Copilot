"""SOP library API (MDM team only): what is in the index, where each document came from, upload, re-index, remove,
connectors and their sync, and the job queue. Every change goes through the queue (app/sources/worker.py), so a
request returns at once and indexing never runs inside a chat request."""
from __future__ import annotations

import asyncio
import re
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Request

from app import audit
from app.config import get_settings
from app.rag.ingest.parse_generic import SUPPORTED
from app.scope import Scope, resolve_scope
from app.sources import connectors as conns
from app.sources import jobs as q

router = APIRouter(prefix="/api/library")


def mdm_team(scope: Scope = Depends(resolve_scope)) -> Scope:
    if scope.role != "mdm_team":
        raise HTTPException(403, "Only the MDM team manages SOP documents.")
    return scope


def _index_docs() -> list[dict]:
    from app.stores.neo4j_store import documents
    return documents()


def _index_state() -> dict:
    from app.sources.live import current_version
    from app.stores import qdrant_store as qs
    return {"version": current_version(), **qs.counts()}


@router.get("/documents")
async def documents(scope: Scope = Depends(mdm_team)):
    reg, idx, state = await asyncio.gather(asyncio.to_thread(q.documents), asyncio.to_thread(_index_docs),
                                           asyncio.to_thread(_index_state))
    by_key = {d["doc_key"]: d for d in idx}
    listed = set()
    for r in reg:
        i = by_key.get(r["doc_key"])
        r["chunks"] = i["chunks"] if i else 0
        if i:
            r["status"] = i["status"]
            listed.add(r["doc_key"])
    # versions in the index that no source registered yet (loaded by the ingest CLI before the library existed)
    for d in idx:
        if d["doc_key"] not in listed:
            reg.append({"id": None, "connector_id": "cli", "connector_name": "Ingest command", "connector_kind": "folder",
                        "file_name": d["file_name"], "doc_key": d["doc_key"], "doc_id": d["doc_id"],
                        "version": str(d["version"]), "title": d["title"], "status": d["status"],
                        "audience": d.get("audience") or "all", "verified": d["verified"], "state": "live",
                        "warnings": [], "chunks": d["chunks"]})
    return {"documents": reg, "index": state, "supported": list(SUPPORTED), "max_mb": get_settings().ingest_max_mb}


@router.post("/upload")
async def upload(request: Request, scope: Scope = Depends(mdm_team)):
    """Body = the file's bytes. File name in the x-file-name header (URL-encoded); doc_id, version, title,
    effective_date, status, audience as query parameters (all optional: read from the file when left out)."""
    from urllib.parse import unquote
    name = Path(unquote(request.headers.get("x-file-name", ""))).name
    if not name or Path(name).suffix.lower() not in SUPPORTED:
        raise HTTPException(400, f"Choose a {', '.join(SUPPORTED)} file.")
    data = await request.body()
    limit = get_settings().ingest_max_mb * 1024 * 1024
    if not data:
        raise HTTPException(400, "The file is empty.")
    if len(data) > limit:
        raise HTTPException(413, f"The file is larger than {get_settings().ingest_max_mb} MB.")
    if not _looks_like(name, data):
        raise HTTPException(400, "The file's content does not match its type.")
    p = request.query_params
    overrides = {k: p[k].strip()[:200] for k in q.OVERRIDE_KEYS if p.get(k, "").strip()}
    if overrides.get("doc_id") and not re.match(r"^[A-Za-z0-9][A-Za-z0-9._ -]{1,40}$", overrides["doc_id"]):
        raise HTTPException(400, "Document ID: letters, digits and - only (e.g. SOP-MDM-013).")
    if overrides.get("version") and not re.match(r"^\d+(\.\d+){0,3}$", overrides["version"]):
        raise HTTPException(400, "Version: numbers like 1.0 or 2.3.")
    res = await asyncio.to_thread(q.add_upload, name, data, overrides, scope.email)
    audit.write("sop_upload", user=scope.email, file=name, size=len(data), **res, overrides=overrides)
    return res


def _looks_like(name: str, data: bytes) -> bool:
    suf = Path(name).suffix.lower()
    if suf == ".pdf":
        return data[:5] == b"%PDF-"
    if suf == ".docx":
        return data[:2] == b"PK"
    return b"\x00" not in data[:4096]          # text formats


@router.post("/documents/{doc_id}/reindex")
async def reindex(doc_id: int, scope: Scope = Depends(mdm_team)):
    d = await asyncio.to_thread(q.get_document, doc_id)
    if not d or d["state"] == "removed":
        raise HTTPException(404, "Document not found.")
    await asyncio.to_thread(q.update_document, doc_id, state="queued", error=None)
    job = await asyncio.to_thread(q.enqueue, "ingest", doc_id, None, scope.email)
    audit.write("sop_reindex", user=scope.email, document=doc_id, job=job)
    return {"job_id": job}


@router.delete("/documents/{doc_id}")
async def remove(doc_id: int, scope: Scope = Depends(mdm_team)):
    d = await asyncio.to_thread(q.get_document, doc_id)
    if not d or d["state"] == "removed":
        raise HTTPException(404, "Document not found.")
    job = await asyncio.to_thread(q.enqueue, "remove", doc_id, None, scope.email)
    audit.write("sop_remove", user=scope.email, document=doc_id, doc_key=d.get("doc_key"), job=job)
    return {"job_id": job}


@router.post("/index/{doc_key}/remove")
async def remove_index_only(doc_key: str, scope: Scope = Depends(mdm_team)):
    """Remove a document version that is in the index but has no source row (loaded by the ingest CLI)."""
    try:
        row = await asyncio.to_thread(q.adopt_index_only, doc_key, scope.email)
    except KeyError:
        raise HTTPException(404, "That document version is not in the index.") from None
    job = await asyncio.to_thread(q.enqueue, "remove", row, None, scope.email)
    audit.write("sop_remove", user=scope.email, document=row, doc_key=doc_key, job=job)
    return {"job_id": job}


@router.get("/connectors")
async def connectors(scope: Scope = Depends(mdm_team)):
    rows = await asyncio.to_thread(q.connector_rows)
    out = []
    for c in conns.configured():
        out.append({**c.describe(), **{k: v for k, v in rows.get(c.id, {}).items() if k != "id"}})
    configured_kinds = {c.kind for c in conns.configured()}
    return {"connectors": out, "types": [t for t in conns.types() if t["kind"] not in configured_kinds]}


@router.post("/connectors/{connector_id}/sync")
async def sync(connector_id: str, scope: Scope = Depends(mdm_team)):
    try:
        c = conns.get(connector_id)
    except KeyError:
        raise HTTPException(404, "Connector not found.") from None
    if not c.can_sync:
        raise HTTPException(400, f"{c.name} has nothing to sync.")
    if problem := c.problem():
        raise HTTPException(409, problem)
    job = await asyncio.to_thread(q.enqueue, "sync", None, connector_id, scope.email)
    audit.write("sop_sync", user=scope.email, connector=connector_id, job=job)
    return {"job_id": job}


@router.get("/jobs")
async def jobs(scope: Scope = Depends(mdm_team)):
    items = await asyncio.to_thread(q.jobs, 30)
    return {"jobs": items, "active": sum(1 for j in items if j["state"] in ("queued", "running")),
            "worker": get_settings().ingest_worker}
