"""Batch + workflow rows -> status_timeline / cr_list UI blocks (ARCHITECTURE.md §9) and a one-line template summary.
Steps use the MDM tool slot names: Creator -> Approver (HOD) -> Approver1 -> Approver2 -> Validator -> Uploader."""
from __future__ import annotations

from app import clock
from app.tracking import sla
from app.actions.service import check
from app.guardrails.pii import guard_text
from app.scope import Scope

STATUS_LABEL = {"draft": "Draft (not submitted)", "submitted": "Submitted", "in_approval": "In progress",
                "sent_back": "Sent back to you for rework", "rejected": "Rejected",
                "closed": "Batch closed — created / updated in SAP", "withdrawn": "Withdrawn"}
MASTER_LABEL = {"VENDOR": "Vendor master"}
STEP_STATE = {"submitted": "done", "resubmitted": "done", "approved": "done", "pending": "current", "waiting": "upcoming",
              "sent_back": "sent_back", "rejected": "rejected", "skipped": "skipped", "withdrawn": "withdrawn"}


def _name(users, uid):
    u = users.get(uid) if uid else None
    return u["name"] if u else None


def _iso(t):
    return t.astimezone(clock.IST).isoformat(timespec="minutes") if t else None


def build_timeline(scope: Scope, data: dict) -> dict:
    cr, users, now = data["cr"], data["users"], clock.now()
    latest: dict[int, dict] = {}
    for s in data["steps"]:
        latest[s["step_no"]] = s
    steps = []
    for no in sorted(latest):
        s = latest[no]
        acted = s["acted_by_id"]
        delegate = bool(acted and s["approver_id"] and acted != s["approver_id"])
        st = STEP_STATE.get(s["state"], s["state"])
        item = {"step_no": no, "label": "Creator — submitted" if no == 0 else s["step_label"], "role": s["step_role"],
                "who": _name(users, s["approver_id"]), "state": st, "at": _iso(s["acted_at"]),
                "since": _iso(s["entered_at"]) if st == "current" else None}
        if delegate:
            item["acted_by"] = f"{_name(users, acted)} (delegate)"
        if st == "current" and cr["current_holder_is_delegate"]:
            item["acted_by"] = f"with {_name(users, cr['current_holder_id'])} (delegate)"
        if s["comment"] and st in ("sent_back", "rejected", "done") and no != 0:
            item["comment"] = guard_text(s["comment"], scope.role)
        if s["reason_code"]:
            item["reason_code"] = s["reason_code"]
        if no != 0 and (k := sla.step_clock(s, cr.get("priority"), now)):
            item["sla"] = {x: k[x] for x in ("status", "label", "text", "target_h")}
        steps.append(item)
    for label in cr["approval_route"] or []:                      # route steps never entered (e.g. after send-back)
        no = int(label.split(".")[0])
        if no not in latest:
            steps.append({"step_no": no, "label": label.split(". ", 1)[1], "state": "upcoming"})
    steps.sort(key=lambda x: x["step_no"])
    events = [{"kind": "reminder", "at": _iso(r["sent_at"]), "by": _name(users, r["sent_by"]), "to": _name(users, r["sent_to"])}
              for r in data["reminders"]]
    events += [{"kind": f"escalation L{e['level']}", "at": _iso(e["raised_at"]), "by": _name(users, e["raised_by"]),
                "to": _name(users, e["escalated_to"])} for e in data["escalations"]]
    events.sort(key=lambda x: x["at"])
    since_wd = clock.working_days_between(cr["pending_since"], now) if cr["pending_since"] and cr["status"] == "in_approval" else None
    status_label = STATUS_LABEL.get(cr["status"], cr["status"])
    if cr["status"] == "in_approval":
        holder = _name(users, cr["current_holder_id"])
        status_label = f"In progress — with {cr['current_step_label']}: {holder}"
    sent_back = next(({"by": _name(users, s["acted_by_id"]), "at": _iso(s["acted_at"]), "reason_code": s["reason_code"],
                       "comment": guard_text(s["comment"] or "", scope.role)}
                      for s in reversed(data["steps"]) if s["state"] in ("sent_back", "rejected")), None)
    actions = [check(scope, data, k).public() for k in ("remind", "escalate")] if cr["status"] == "in_approval" else []
    vendor = cr["vendor_name"] + (f" ({cr['vendor_code']})" if cr["vendor_code"] else "")
    if cr["status"] == "closed":
        status_label += f" on {cr['closed_at'].astimezone(clock.IST):%d %b %Y}" if cr["closed_at"] else ""
    block = {"type": "status_timeline", "cr_id": cr["cr_id"], "title": f"{cr['change_type_label']} — {vendor}",
             "master": MASTER_LABEL.get(cr.get("master_entity") or "VENDOR", cr.get("master_entity")),
             "status": cr["status"], "status_label": status_label, "since_working_days": since_wd,
             "requester": _name(users, cr["requester_id"]), "created_at": _iso(cr["created_at"]),
             "vendor_type": cr["vendor_type_label"], "state_code": cr["state_code"], "spend_band": cr["spend_band"],
             "rule_ref": cr["rule_ref"], "steps": steps, "events": events,
             "sla": sla.batch_sla(cr, data["steps"], now),
             "sent_back": sent_back if cr["status"] in ("sent_back", "rejected") else None, "actions": actions,
             "documents": [{"doc_type": d["doc_type"], "status": d["status"]} for d in data["documents"]]}
    return block


def summary(block: dict) -> str:
    """Deterministic one-liner shown under the card (no LLM)."""
    st = block["status"]
    if st == "in_approval":
        cur = next((s for s in block["steps"] if s["state"] == "current"), None)
        holder = block["status_label"].split(": ", 1)[-1]
        s = f"{block['cr_id']} is in progress, lying with {holder} at {cur['label'] if cur else 'the current step'}"
        if block["since_working_days"] is not None:
            s += f" for {block['since_working_days']} working day{'s' if block['since_working_days'] != 1 else ''}"
        s += "."
        rem = [e for e in block["events"] if e["kind"] == "reminder"]
        if rem:
            s += f" Last reminder: {rem[-1]['at'][:10]} by {rem[-1]['by']}."
        nxt = [x["label"] for x in block["steps"] if x["state"] == "upcoming"]
        if nxt:
            s += " Next: " + " → ".join(nxt) + ", then the batch is closed."
        else:
            s += " This is the last step: the Uploader posts it to SAP and closes the batch."
        if cur and cur.get("acted_by"):
            s += f" The step is {cur['acted_by']}."
        return s + sla_sentence(block)
    if st in ("sent_back", "rejected") and block.get("sent_back"):
        sb = block["sent_back"]
        verb = "was sent back" if st == "sent_back" else "was rejected"
        out = f"{block['cr_id']} {verb} by {sb['by']} ({sb['reason_code'] or 'no code'}): {sb['comment']}"
        return out + (" The SLA clock is paused until you resubmit." if st == "sent_back" and block.get("sla") else "")
    return f"{block['cr_id']}: {block['status_label']}." + sla_sentence(block)


SLA_WORD = {"on_track": "on track", "at_risk": "about to breach", "breached": "breached"}


def sla_sentence(block: dict) -> str:
    """' SLA: step 1 wd 2 h over (target 1 wd); overall 3 wd left.' (SOP-MDM-011 Table 6-2)"""
    k = block.get("sla")
    if not k or k["status"] == "stopped":
        return ""
    parts = []
    if k["step"]:
        st = k["step"]
        parts.append(f"{SLA_WORD[st['status']]} at this step, {st['text']} (target {sla.fmt_hours(st['target_h'])})")
    ov = k["overall"]
    if block["status"] == "closed":
        parts.append(f"{'within SLA' if ov['status'] == 'met' else 'SLA missed'} overall ({ov['text']})")
    elif ov["status"] == "paused":
        parts.append("overall clock paused")
    else:
        parts.append(f"overall {SLA_WORD[ov['status']]}, {ov['text']} (target {sla.fmt_hours(ov['target_h'])})")
    return " SLA" + (" (urgent: half time)" if k["urgent"] else "") + ": " + "; ".join(parts) + "."



def _row_sla(r: dict, now) -> dict | None:
    k = sla.batch_sla(r, r.get("steps") or [], now)
    if not k or k["status"] == "stopped":
        return None
    main = k["step"] or k["overall"]
    return {"status": k["status"], "label": k["label"], "text": main["text"] if r["status"] != "closed" else k["overall"]["text"],
            "urgent": k["urgent"]}


def build_list(title: str, rows: list[dict], scope: Scope) -> dict:
    now = clock.now()
    out = []
    for r in rows:
        wd = clock.working_days_between(r["pending_since"], now) if r["pending_since"] and r["status"] == "in_approval" else None
        out.append({"cr_id": r["cr_id"], "type": r["change_type_label"], "vendor": r["vendor_name"], "status": r["status"],
                    "with": (r["holder"] + (" (delegate)" if r["current_holder_is_delegate"] else "")) if r["holder"] and r["status"] == "in_approval" else None,
                    "step": r["current_step_label"] if r["status"] == "in_approval" else None,
                    "pending_working_days": wd, "sla": _row_sla(r, now), "requester": r["requester"], "created": r["created_at"].date().isoformat()})
    return {"type": "cr_list", "title": f"{title} ({len(out)})", "rows": out, "total_rows": len(out)}
