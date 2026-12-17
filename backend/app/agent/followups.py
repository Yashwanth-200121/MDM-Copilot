"""Three suggested follow-up questions after every answer. Rule-based and zero-token (no extra model call, no extra
latency): built from the route and the cards the answer showed (batch id, status, change type, vendor type). Every
suggestion is a question the router answers itself; remind is offered as a preview only (nothing is sent without
Confirm). Escalation is never suggested, and nothing repeats the question just asked."""
from __future__ import annotations

import re

from app.kg.extract import CHANGE_TYPES, VENDOR_TYPES
from app.rag.synonyms import analyse

MAX = 3
TITLE_MAX = 44
CT_BY_LABEL = {k.lower(): v for k, v in CHANGE_TYPES.items()}
CT_PHRASE = {v: k.lower().replace("–", "-") for k, v in CHANGE_TYPES.items()}
CT_PHRASE.update({"CREATE": "new vendor creation", "BLOCK": "vendor block", "UNBLOCK": "vendor unblock",
                  "EXTEND": "company code extension", "GST_CHANGE": "GSTIN update", "MSME_UPDATE": "MSME status update"})
VT_BY_LABEL = {v.lower(): k for k, v in VENDOR_TYPES.items()}
VT_PHRASE = {"DOM_GOODS": "domestic goods", "DOM_SERV": "domestic service", "MSME": "MSME", "INDIV": "proprietor",
             "IMPORT": "import", "ONE_TIME": "one-time", "GOVT": "government"}
STARTERS = {
    "requester": ["What's pending?", "Is anything missing in my draft?", "Which documents does a new MSME vendor need?",
                  "Who approves a bank details change above 50 lakh?"],
    "approver": ["What's pending with me?", "Can I delegate my approvals while on leave?",
                 "Who approves a legal name change?"],
    "mdm_team": ["What's pending with me?", "Show the MDM queue", "What are the rejection reason codes?",
                 "How must an unmasked Aadhaar copy be handled?"],
}


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9 ]", "", s.lower()).strip()


def _item(message: str) -> dict:
    title = message if len(message) <= TITLE_MAX else message[:TITLE_MAX].rsplit(" ", 1)[0] + "…"
    return {"title": title, "message": message}


def _codes(block: dict) -> tuple[str | None, str | None]:
    """change type, vendor type of a status/missing-items card."""
    ct = block.get("change_type") or CT_BY_LABEL.get(str(block.get("title", "")).split(" — ")[0].strip().lower())
    vt = block.get("vendor_type_code") or VT_BY_LABEL.get(str(block.get("vendor_type", "")).lower())
    return ct, vt


def _docs_q(ct: str | None, vt: str | None) -> str | None:
    if ct == "CREATE" and vt:
        return f"Which documents does a new {VT_PHRASE[vt]} vendor need?"
    if ct and ct != "CREATE":
        return f"What documents do I need for a {CT_PHRASE[ct]}?"
    return None


def _approver_q(ct: str | None, vt: str | None) -> str | None:
    if ct == "CREATE" and vt:
        return f"Who approves a new {VT_PHRASE[vt]} vendor?"
    if ct:
        return f"Who approves a {CT_PHRASE[ct]}?"
    return None


def build(intent: str, question: str, role: str, blocks: list[dict]) -> list[dict]:
    by_type: dict[str, dict] = {}
    for b in blocks:
        by_type.setdefault(b.get("type", ""), b)
    out: list[str | None] = []
    tl, mi, cl = by_type.get("status_timeline"), by_type.get("missing_items"), by_type.get("cr_list")

    if tl:
        cid, st = tl["cr_id"], tl.get("status")
        ct, vt = _codes(tl)
        if mi and not mi.get("complete"):
            out.append(_docs_q(ct, vt))
        elif st in ("draft", "in_approval", "sent_back", "submitted"):
            out.append(f"What's missing in {cid}?")
        if st == "in_approval" and role != "approver" and any(a.get("kind") == "remind" and a.get("enabled")
                                                             for a in tl.get("actions") or []):
            out.append(f"Remind the approver of {cid}")
        out.append(_approver_q(ct, vt))
        if st in ("sent_back", "rejected"):
            out.append("How does the send-back and rework process work?")
        out.append("What is the escalation rule for pending batches?")
    elif bf := by_type.get("batch_fields"):            # a field / details / review answer about one batch
        cid, st = bf["cr_id"], bf.get("status")
        ct, vt = _codes(bf)
        out.append(f"Where is {cid}?")
        if st in ("draft", "in_approval", "sent_back") and not mi:
            out.append(f"What's missing in {cid}?")
        out.append(f"Show all details of {cid}" if bf.get("heading") != "All fields" else f"What are the bank details of {cid}?")
        out.append(_approver_q(ct, vt))
    elif mi:
        cid = mi["cr_id"]
        ct, vt = _codes(mi)
        out += [f"Where is {cid}?", _docs_q(ct, vt) if mi.get("complete") else _approver_q(ct, vt),
                "What happens if a document is missing?"]
    elif cl:
        rows = cl.get("rows") or []
        open_rows = [r for r in rows if r.get("status") == "in_approval"]
        oldest = max(open_rows, key=lambda r: r.get("pending_working_days") or 0, default=None)
        draft = next((r for r in rows if r.get("status") == "draft"), None)
        if oldest:
            out.append(f"Where is {oldest['cr_id']}?")
        if draft:
            out.append(f"What's missing in {draft['cr_id']}?")
        elif rows:
            out.append(f"What's missing in {rows[0]['cr_id']}?")
        if any(r.get("sla") for r in rows) and "sla" not in (cl.get("title") or "").lower():
            out.append("Which batches breached SLA?")
        elif "sla" in (cl.get("title") or "").lower():
            out.append("What is the SLA for each approval step?")
        out.append({"requester": "Show my drafts", "approver": "Can I delegate my approvals while on leave?",
                    "mdm_team": "What are the rejection reason codes?"}[role])
    elif intent == "sop":
        info = analyse(question)
        ct = info.change_types[0] if info.change_types else None
        vt = info.vendor_types[0] if info.vendor_types else None
        if "approval_chain" in by_type:
            out.append(_docs_q(ct or "CREATE", vt))
        if "doc_checklist" in by_type:
            out.append(_approver_q(ct or "CREATE", vt))
        if ct == "BANK_CHANGE":
            out.append("How is a new bank account verified?")
        if vt == "MSME" or ct == "MSME_UPDATE":
            out.append("What happens if the Udyam certificate is missing?")
        out += ["What happens if a document is missing?", "Can I delegate my approvals while on leave?"]
    elif intent in ("remind", "escalate"):
        cid = next((b.get("cr_id") for b in blocks if b.get("cr_id")), None)
        if cid:
            out += [f"Where is {cid}?", f"What's missing in {cid}?"]
        out.append("What is the escalation rule for pending batches?")

    seen, items = {_norm(question)}, []
    for m in out + STARTERS[role]:
        if m and _norm(m) not in seen:
            seen.add(_norm(m))
            items.append(_item(m))
        if len(items) == MAX:
            break
    return items
