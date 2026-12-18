"""Home-screen overview: a few role-specific numbers and the batches that need attention first.

Built for the business goals of the copilot (README §1): fewer send-backs (drafts checked before submission), fewer
"where is my request?" e-mails (who holds what), SLA compliance (breached / about to breach first) and approver
throughput (what is waiting on me, and for how long).

Deterministic and role-scoped: it reuses list_crs (scope applied in SQL) and the same SLA and missing-items logic as
the chat, so the numbers on the home screen always match the answers in the chat. No model calls, cost ₹0.
Every tile and button carries a question (`ask`) that the router answers, so a click simply asks it in the chat."""
from __future__ import annotations

from app import clock
from app.scope import Scope
from app.tracking import checklist
from app.tracking import queries as tq
from app.tracking.timeline import build_list

OPEN = ("in_approval", "sent_back")
MAX_DRAFT_CHECKS = 10        # each check loads one batch; drafts are few, this only bounds the worst case
MAX_ATTENTION = 5


def _sla(r: dict) -> str | None:
    return (r.get("sla") or {}).get("status") if r["status"] in OPEN else None


def _urgency(r: dict) -> tuple:
    """Sort key, most urgent first: breached, then about to breach, then the rest; within a group the batch that has
    used the largest share of its SLA time comes first, then urgent priority, then age."""
    rank = {"breached": 0, "at_risk": 1}.get(_sla(r) or "", 2)
    sla = r.get("sla") or {}
    return (rank, -(sla.get("pct") or 0), not sla.get("urgent"), -(r.get("pending_working_days") or 0))


def _tone(bad: int, warn: int = 0) -> str:
    return "red" if bad else "amber" if warn else "green"


def _item(r: dict, reason: str, tone: str, actions: list[tuple[str, str]]) -> dict:
    return {"cr_id": r["cr_id"], "vendor": r["vendor"], "type": r["type"], "reason": reason, "tone": tone,
            "actions": [{"label": label, "ask": ask} for label, ask in actions]}


def _reason(r: dict, viewer: str | None = None) -> tuple[str, str]:
    s = _sla(r)
    holder = r.get("with")
    where = f" · with {holder}" if holder and not (viewer and holder.startswith(viewer)) else ""
    if r["status"] == "sent_back":
        return "Sent back to you: fix and resubmit", "red"
    if s == "breached":
        return f"SLA breached ({r['sla']['text']}){where}", "red"
    if s == "at_risk":
        return f"About to breach SLA ({r['sla']['text']}){where}", "amber"
    wd = r.get("pending_working_days")
    return (f"Waiting {wd} working day{'s' if wd != 1 else ''}{where}" if wd is not None else "In progress" + where), "grey"


def _requester(scope: Scope) -> dict:
    _, raw = tq.list_crs(scope, "mine", 500)
    rows = build_list("", raw, scope)["rows"]
    open_rows = [r for r in rows if r["status"] in OPEN]
    in_prog = [r for r in rows if r["status"] == "in_approval"]
    sent_back = [r for r in rows if r["status"] == "sent_back"]
    breached = [r for r in open_rows if _sla(r) == "breached"]
    at_risk = [r for r in open_rows if _sla(r) == "at_risk"]
    drafts = [r for r in rows if r["status"] == "draft"]
    gaps: dict[str, int] = {}                    # draft batch ID -> number of missing items
    for r in drafts[:MAX_DRAFT_CHECKS]:
        data = tq.get_cr(scope, r["cr_id"])
        chk = checklist.check(data) if data else None
        if chk and not chk["complete"]:
            gaps[r["cr_id"]] = len(chk["missing_docs"]) + len(chk["problem_docs"]) + len(chk["missing_fields"])
    oldest = max((r["pending_working_days"] or 0 for r in in_prog), default=0)

    tiles = [
        {"key": "in_progress", "label": "In progress", "value": len(in_prog),
         "sub": f"oldest waiting {oldest} working days" if in_prog else "nothing in approval", "tone": "blue",
         "ask": "Show my open batches"},
        {"key": "sla", "label": "SLA breached", "value": len(breached),
         "sub": f"{len(at_risk)} about to breach", "tone": _tone(len(breached), len(at_risk)),
         "ask": "Which batches breached SLA?"},
        {"key": "sent_back", "label": "Sent back to you", "value": len(sent_back),
         "sub": "fix and resubmit" if sent_back else "none to fix", "tone": _tone(len(sent_back)),
         "ask": "What's pending with me?"},
        {"key": "drafts", "label": "Drafts not ready", "value": len(gaps),
         "sub": f"of {len(drafts)} draft{'s' if len(drafts) != 1 else ''}: avoid a send-back", "tone": _tone(0, len(gaps)),
         "ask": "Is anything missing in my drafts?"},
    ]
    # What the requester must do comes first (sent back, drafts with gaps), then what others hold too long.
    attention = [_item(r, *_reason(r), [("Open", f"Where is {r['cr_id']}?"), ("What's missing", f"What's missing in {r['cr_id']}?")])
                 for r in sent_back]
    for r in drafts:
        if r["cr_id"] in gaps:
            n = gaps[r["cr_id"]]
            attention.append(_item(r, f"Draft: {n} item{'s' if n != 1 else ''} missing before you submit", "amber",
                                   [("What's missing", f"What's missing in {r['cr_id']}?")]))
    for r in sorted(breached + at_risk, key=_urgency):
        attention.append(_item(r, *_reason(r), [("Open", f"Where is {r['cr_id']}?"), ("Remind", f"Remind the approver of {r['cr_id']}")]))
    return {"tiles": tiles, "attention": attention}


def _approver(scope: Scope) -> dict:
    _, raw = tq.list_crs(scope, "pending_with_me", 500)
    rows = build_list("", raw, scope)["rows"]
    breached = [r for r in rows if _sla(r) == "breached"]
    at_risk = [r for r in rows if _sla(r) == "at_risk"]
    urgent = [r for r in rows if (r.get("sla") or {}).get("urgent")]
    oldest = max(rows, key=lambda r: r.get("pending_working_days") or 0, default=None)
    tiles = [
        {"key": "waiting", "label": "Waiting on you", "value": len(rows),
         "sub": "your approval queue" if rows else "all clear", "tone": "blue", "ask": "What's pending with me?"},
        {"key": "sla", "label": "SLA breached", "value": len(breached), "sub": f"{len(at_risk)} about to breach",
         "tone": _tone(len(breached), len(at_risk)), "ask": "Which batches breached SLA?"},
        {"key": "oldest", "label": "Oldest waiting", "value": (oldest or {}).get("pending_working_days") or 0,
         "unit": "working days", "sub": oldest["cr_id"] if oldest else "nothing waiting",
         "tone": _tone(0, 1 if oldest and (oldest.get("pending_working_days") or 0) >= 3 else 0),
         "ask": f"Where is {oldest['cr_id']}?" if oldest else "What's pending with me?"},
        {"key": "urgent", "label": "Urgent priority", "value": len(urgent), "sub": "half the normal SLA time",
         "tone": _tone(0, len(urgent)), "ask": "What's pending with me?"},
    ]
    attention = [_item(r, *_reason(r, scope.name), [("Open", f"Where is {r['cr_id']}?")]) for r in sorted(rows, key=_urgency)]
    return {"tiles": tiles, "attention": attention}


def _mdm(scope: Scope) -> dict:
    _, q_raw = tq.list_crs(scope, "queue", 500)
    _, o_raw = tq.list_crs(scope, "open", 500)
    _, m_raw = tq.list_crs(scope, "pending_with_me", 500)
    queue = build_list("", q_raw, scope)["rows"]
    open_rows = build_list("", o_raw, scope)["rows"]
    at_validator = sum(1 for r in queue if "validator" in (r.get("step") or "").lower())
    breached = [r for r in open_rows if _sla(r) == "breached"]
    at_risk = [r for r in open_rows if _sla(r) == "at_risk"]
    sent_back = [r for r in open_rows if r["status"] == "sent_back"]
    tiles = [
        {"key": "queue", "label": "MDM queue", "value": len(queue),
         "sub": f"{at_validator} at Validator · {len(queue) - at_validator} at Uploader", "tone": "blue",
         "ask": "Show the MDM queue"},
        {"key": "mine", "label": "With you", "value": len(m_raw), "sub": "assigned to you", "tone": "blue",
         "ask": "What's pending with me?"},
        {"key": "sla", "label": "SLA breached", "value": len(breached),
         "sub": f"{len(at_risk)} about to breach · all {len(open_rows)} open", "tone": _tone(len(breached), len(at_risk)),
         "ask": "Which batches breached SLA?"},
        {"key": "sent_back", "label": "Sent back", "value": len(sent_back), "sub": "waiting on requesters",
         "tone": _tone(0, len(sent_back)), "ask": "Show all open batches"},
    ]
    attention = [_item(r, *_reason(r, scope.name), [("Open", f"Where is {r['cr_id']}?")]) for r in sorted(queue, key=_urgency)]
    return {"tiles": tiles, "attention": attention}


def build(scope: Scope) -> dict:
    out = {"requester": _requester, "approver": _approver, "mdm_team": _mdm}[scope.role](scope)
    total = len(out["attention"])
    out["attention"] = out["attention"][:MAX_ATTENTION]
    out["attention_total"] = total
    out["as_of"] = clock.now().isoformat()
    return out
