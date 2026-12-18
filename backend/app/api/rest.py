"""REST endpoints: action confirm/cancel (deterministic, no LLM), source passages for the drawer, health."""
from __future__ import annotations

import asyncio
import re

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import JSONResponse
from pydantic import BaseModel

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


@router.get("/overview")
async def overview(scope: Scope = Depends(resolve_scope)):
    """Home-screen numbers and attention list for the signed-in role (no model, scope applied in SQL)."""
    from app.tracking import overview as ov
    return await asyncio.to_thread(ov.build, scope)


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



KEY_FIELDS = ("Name 1 (legal name)", "Tax Number 1 (PAN)", "GSTIN", "City", "Region (state)", "Bank account", "Contact person")


def _batch_context(scope: Scope, cr_id: str) -> dict | None:
    """What the batch screen of the MDM tool would show next to the chat, and the chat answers never do: the vendor
    record, every document on file, other batches on the same vendor (conflicting changes), who an escalation goes
    to, and the SOP rule's own notes. Same visibility as the chat (get_cr is role-scoped); PII masked by role."""
    from app.db.pg import connect
    from app.kg import query as kgq
    from app.tracking import queries as tq
    data = tq.get_cr(scope, cr_id)
    if not data:
        return None
    cr, users, g = data["cr"], data["users"], lambda v: guard_text(str(v), scope.role) if v not in (None, "") else None
    name = lambda uid: users.get(uid, {}).get("name") if uid else None

    v = data["vendor"]
    if v:
        vendor = {"source": f"Vendor master {v['vendor_code']}", "rows": [
            ("Status", v["status"]), ("PAN", v["pan_masked"]), ("GSTIN", g(v["gstin"]) or (v.get("gst_category") or "").replace("Unregistered", "Not registered for GST") or None), ("Bank account", v["bank_account_masked"])]}
    else:
        f = {x["field"]: x["value"] for x in data["fields"]}
        vendor = {"source": "Entered on this batch (new vendor)", "rows": [
            (k, g(f.get(k))) for k in KEY_FIELDS if f.get(k) and k != "Name 1 (legal name)"]}
    vendor["rows"] = [{"label": a, "value": b} for a, b in vendor["rows"] if b]

    docs = [{"name": d["doc_name"] or d["doc_type"], "status": d["status"]} for d in data["documents"]]

    where, p = tq.visible_sql(scope)
    with connect() as conn:
        rows = conn.execute(f"""SELECT cr.cr_id, cr.change_type_label, cr.status, cr.created_at FROM mdg_change_request cr
                                WHERE cr.cr_id <> %(id)s AND {where}
                                  AND (cr.vendor_code = %(vc)s::text OR lower(cr.vendor_name) = lower(%(vn)s::text))
                                ORDER BY cr.created_at DESC LIMIT 8""",
                            {**p, "id": cr_id, "vc": cr["vendor_code"], "vn": cr["vendor_name"]}).fetchall()
    related = [{"cr_id": r[0], "type": r[1], "status": r[2], "open": r[2] in ("in_approval", "sent_back", "draft"),
                "same_type": r[1] == cr["change_type_label"]} for r in rows]

    holder = cr["current_holder_id"] if cr["status"] == "in_approval" else None
    appr = users.get(cr["current_approver_id"]) if holder else None
    people = [{"role": "Raised by", "name": name(cr["requester_id"])}]
    if holder:
        people.append({"role": "With now", "name": name(holder) + (" (delegate)" if cr["current_holder_is_delegate"] else "")})
        if appr and appr.get("manager_id"):
            people.append({"role": "Escalation goes to", "name": name(appr["manager_id"]), "note": f"manager of {appr['name']}"})
    if data["delegation"]:
        d = data["delegation"]
        people.append({"role": "Delegation", "name": f"{name(d['delegator_id'])} → {name(d['delegate_id'])}",
                       "note": f"{d['valid_from']:%d %b} to {d['valid_to']:%d %b}" if d.get("valid_to") else None})

    rule = None
    rules = kgq.approval_chain(cr["change_type"], cr["vendor_type"], cr["annual_spend_inr"])
    want = re.search(r"row (\d+)$", cr.get("rule_ref") or "")
    r = next((x for x in rules if want and str(x["source_row"]) == want.group(1)), rules[0] if rules else None)
    if r:
        rule = {"notes": r["notes"], "delegation": r["delegation_text"],
                "not_delegable": [x["label"] for x in r["steps"] if not x["delegable"]],
                "footnotes": [f"[{f['mark']}] {f['text']}" for f in r["footnotes"]][:2],
                "source": cr.get("rule_ref") or f"SOP-MDM-005 Table 4-1 row {r['source_row']}"}
    return {"cr_id": cr_id, "vendor": vendor, "documents": docs, "related": related, "people": people, "rule": rule}


@router.get("/batches/{cr_id}/context")
async def batch_context(cr_id: str, scope: Scope = Depends(resolve_scope)):
    out = await asyncio.to_thread(_batch_context, scope, cr_id)
    if out is None:
        raise HTTPException(404, "batch not found")
    return out


# ---- Workspace: the worklist and one batch's page (same data and role scope as the chat tools, no LLM) -----------
LIST_MODES = {"auto", "all", "mine", "pending_with_me", "queue", "open", "drafts"}


@router.get("/batches")
async def batches(mode: str = "auto", scope: Scope = Depends(resolve_scope)):
    """The worklist: requester -> their batches, approver -> pending with them, MDM team -> every open batch."""
    from app.tracking import queries as tq
    from app.tracking.timeline import build_list
    if mode not in LIST_MODES:
        raise HTTPException(400, f"mode must be one of {sorted(LIST_MODES)}")
    if mode == "auto":
        mode = {"requester": "mine", "approver": "pending_with_me", "mdm_team": "open"}[scope.role]
    title, rows = await asyncio.to_thread(tq.list_crs, scope, mode, 300)
    out = build_list(title, rows, scope)
    out["mode"] = mode
    return out


@router.get("/batches/{cr_id}")
async def batch_page(cr_id: str, scope: Scope = Depends(resolve_scope)):
    """Everything about one batch for its page: the status card, the SOP checklist, the batch file, and the
    one-sentence answer the chat would give."""
    from app.tracking import checklist, queries as tq
    from app.tracking.timeline import build_timeline, status_lead
    data = await asyncio.to_thread(tq.get_cr, scope, cr_id)
    if not data:
        raise HTTPException(404, "batch not found")
    timeline, chk, ctx = await asyncio.gather(asyncio.to_thread(build_timeline, scope, data),
                                              asyncio.to_thread(checklist.check, data),
                                              asyncio.to_thread(_batch_context, scope, cr_id))
    from app.actions import decide
    why = decide.eligible(scope, data["cr"])
    return {"cr_id": cr_id, "lead": status_lead(timeline, scope), "timeline": timeline, "missing": chk, "context": ctx,
            "decide": {"allowed": why is None, "reason": why, "codes": decide.SEND_BACK_CODES}}


class Decision(BaseModel):
    decision: str
    reason_code: str | None = None
    comment: str | None = None


@router.post("/batches/{cr_id}/decision")
async def batch_decision(cr_id: str, body: Decision, scope: Scope = Depends(resolve_scope)):
    """Preview an approve / send back. Nothing changes until POST /api/actions/{action_id}/confirm."""
    from app.actions import decide
    res = await asyncio.to_thread(decide.propose, scope, cr_id, body.decision, body.reason_code, body.comment)
    audit.write("decision_preview", user=scope.email, cr_id=cr_id, decision=body.decision, ok=res.get("ok"),
                action_id=res.get("action_id"), error=res.get("error"))
    if not res.get("ok"):
        return JSONResponse(res, status_code=409)
    return res
