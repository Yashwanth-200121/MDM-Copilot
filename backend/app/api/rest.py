"""REST endpoints: action confirm/cancel (deterministic, no LLM), source passages for the drawer, health."""
from __future__ import annotations

import asyncio

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import JSONResponse

from app import audit
from app.actions import service as actions
from app.config import get_settings
from app.guardrails.pii import guard_text
from app.scope import Scope, resolve_scope
from app.stores import qdrant_store as qs

router = APIRouter(prefix="/api")


@router.post("/actions/{action_id}/confirm")
async def confirm(action_id: str, scope: Scope = Depends(resolve_scope)):
    res = await asyncio.to_thread(actions.confirm, scope, action_id)
    audit.write("action_confirm", user=scope.email, action_id=action_id, ok=res.get("ok"), text=res.get("text"))
    if not res.get("ok"):
        return JSONResponse({"ok": False, "ui": {"type": "action_result", "action_id": action_id, "ok": False,
                                                 "text": res.get("text")}}, status_code=res.get("status", 409))
    return res


@router.post("/actions/{action_id}/cancel")
async def cancel(action_id: str, scope: Scope = Depends(resolve_scope)):
    res = await asyncio.to_thread(actions.cancel, scope, action_id)
    audit.write("action_cancel", user=scope.email, action_id=action_id, ok=res.get("ok"))
    return res


@router.get("/sources/{chunk_id:path}")
async def source(chunk_id: str, scope: Scope = Depends(resolve_scope)):
    rows = await asyncio.to_thread(qs.get_chunks, [chunk_id])
    if not rows or (rows[0].get("audience", "all") != "all" and scope.role != "mdm_team"):
        raise HTTPException(404, "not found")
    p = rows[0]
    return {k: p.get(k) for k in ("chunk_id", "doc_id", "version", "doc_title", "status", "section_number", "section_title",
                                  "section_path", "table_number", "table_caption", "page_start", "page_end", "kind",
                                  "context_prefix", "file_name", "row_start", "row_end")} | {
        "content": guard_text(p["content"], scope.role)}


@router.get("/health")
async def health():
    from app.llm import azure
    from app.rag import rerank
    out = {"status": "ok", "llm": "configured" if azure.available() else "not configured", "reranker": rerank.status()}
    try:
        out["qdrant"] = await asyncio.to_thread(qs.counts)
    except Exception as e:
        out["qdrant"], out["status"] = f"down: {type(e).__name__}", "degraded"
    try:
        from app.stores.neo4j_store import run
        out["neo4j"] = (await asyncio.to_thread(run, "MATCH (a:ApprovalRule) RETURN count(a) AS n"))[0]["n"]
    except Exception as e:
        out["neo4j"], out["status"] = f"down: {type(e).__name__}", "degraded"
    s = get_settings()
    out["embeddings"] = f"{s.embed_provider}:{s.embed_model}" if s.embeddings_configured else "not configured"
    return out
