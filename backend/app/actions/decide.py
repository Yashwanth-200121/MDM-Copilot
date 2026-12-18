"""Approve / send back the step a user is holding (SOP-MDM-005 route, SOP-MDM-011 Table 4-1 reason codes).

Same safety as remind/escalate (service.py): propose -> frozen `action` row with exactly what will happen (who gets
the batch next) -> the user confirms -> eligibility is checked again with the confirming user's scope and the batch
must not have moved -> one transaction updates the step and the batch, plus a notification_outbox row. No LLM.
"""
from __future__ import annotations

import secrets
from datetime import timedelta

from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from app import clock
from app.config import get_settings
from app.db.pg import connect
from app.scope import Scope
from app.tracking import checklist
from app.tracking.queries import get_cr

SOURCE = "SOP-MDM-005 Table 4-1; SOP-MDM-011 Table 4-1"
MAX_COMMENT = 300
# SOP-MDM-011 Table 4-1: the codes whose action is "Send back" (R03, R08, R11, R12 are rejections)
SEND_BACK_CODES = {
    "R01": "Mandatory document missing", "R02": "Document expired", "R04": "Data does not match documents",
    "R05": "GSTIN / state mismatch", "R06": "Unmasked Aadhaar attached", "R07": "Bank name mismatch / penny-drop failed",
    "R09": "Business justification unclear", "R10": "Wrong vendor type or change type",
}
# who works each kind of step, when the step has nobody assigned yet
ROLE_TITLE = {"validator": "%(Validator)%", "uploader": "%(Uploader)%", "finance": "Finance Executive%",
              "procurement_head": "Procurement Head%"}


def eligible(scope: Scope, cr: dict) -> str | None:
    """None when the user may decide the current step, else why not."""
    if cr["status"] != "in_approval" or not cr["current_holder_id"]:
        return "Only a batch that is in approval can be approved or sent back."
    if scope.role == "requester":
        return "Requesters cannot approve batches."
    if cr["current_holder_id"] != scope.user_id:
        return "Only the person this step is waiting on can approve it or send it back."
    if cr["requester_id"] == scope.user_id:
        return "You raised this batch, so you cannot approve it (segregation of duties)."
    return None


def _assignee(conn, cr: dict, step: dict, acted: set[str]) -> dict | None:
    """Who the next step goes to. HOD = the requester's manager; Procurement Head = the head usually responsible for
    the batch's state; Finance / Validator / Uploader = the least-loaded person in that role. Nobody who already
    acted on the batch (an Uploader must not also be its Validator)."""
    role = step["step_role"]
    if step.get("approver_id"):
        uid = step["approver_id"]
    elif role == "hod":
        uid = conn.execute("SELECT manager_id FROM mdg_user WHERE user_id=%s", (cr["requester_id"],)).fetchone()["manager_id"]
    else:
        uid = None
        if role == "procurement_head" and cr.get("state_code"):
            r = conn.execute("""SELECT s.approver_id FROM mdg_cr_step s JOIN mdg_change_request c USING (cr_id)
                                WHERE s.step_role='procurement_head' AND c.state_code=%s AND s.approver_id IS NOT NULL
                                GROUP BY 1 ORDER BY count(*) DESC LIMIT 1""", (cr["state_code"],)).fetchone()
            uid = r["approver_id"] if r else None
        if not uid and role in ROLE_TITLE:
            r = conn.execute("""SELECT u.user_id FROM mdg_user u
                                WHERE u.title ILIKE %s AND NOT (u.user_id = ANY(%s))
                                ORDER BY (SELECT count(*) FROM mdg_change_request c
                                          WHERE c.current_holder_id = u.user_id AND c.status='in_approval'), u.user_id
                                LIMIT 1""", (ROLE_TITLE[role], list(acted))).fetchone()
            uid = r["user_id"] if r else None
    if not uid:
        return None
    u = conn.execute("SELECT user_id, name, title, on_leave_from, on_leave_to FROM mdg_user WHERE user_id=%s", (uid,)).fetchone()
    out = {"approver_id": u["user_id"], "holder_id": u["user_id"], "name": u["name"], "title": u["title"], "delegate": False}
    today = clock.now().date()
    if u["on_leave_from"] and u["on_leave_from"] <= today <= (u["on_leave_to"] or today):
        d = conn.execute("""SELECT d.delegate_id, x.name, x.title FROM mdg_delegation d JOIN mdg_user x ON x.user_id = d.delegate_id
                            WHERE d.delegator_id=%s AND d.valid_from <= %s AND d.valid_to >= %s
                            ORDER BY d.valid_from DESC LIMIT 1""", (uid, today, today)).fetchone()
        if d:
            out.update(holder_id=d["delegate_id"], name=f"{d['name']} (delegate of {u['name']})", title=d["title"], delegate=True)
    return out


def _plan(scope: Scope, data: dict, decision: str) -> dict:
    """What confirming would do: the step being decided, and where the batch goes."""
    cr, steps = data["cr"], data["steps"]
    cur = next(s for s in steps if s["state"] == "pending" and s["step_no"] == cr["current_step"])
    plan = {"cr_id": cr["cr_id"], "decision": decision, "seq": cur["seq"], "step_no": cur["step_no"],
            "step_label": cur["step_label"], "holder_id": cr["current_holder_id"]}
    if decision == "send_back":
        req = next(iter(u for u in data["users"].values() if u["user_id"] == cr["requester_id"]), None)
        plan["next"] = {"to": "requester", "holder_id": cr["requester_id"], "name": req["name"] if req else "the requester"}
        return plan
    nxt = next((s for s in steps if s["seq"] > cur["seq"] and s["state"] == "waiting"), None)
    if not nxt:
        plan["next"] = {"to": "close"}
        return plan
    acted = {s["acted_by_id"] for s in steps if s["acted_by_id"]} | {scope.user_id, cr["requester_id"]}
    with connect() as conn:
        conn.row_factory = dict_row
        who = _assignee(conn, cr, nxt, acted)
    plan["next"] = {"to": "step", "seq": nxt["seq"], "step_no": nxt["step_no"], "step_label": nxt["step_label"], **(who or {})}
    return plan


def propose(scope: Scope, cr_id: str, decision: str, reason_code: str | None = None, comment: str | None = None) -> dict:
    if decision not in ("approve", "send_back"):
        return {"ok": False, "error": "decision must be approve or send_back"}
    data = get_cr(scope, cr_id)
    if not data:
        return {"ok": False, "error": f"{cr_id} was not found or is not visible to you."}
    why = eligible(scope, data["cr"])
    if why:
        return {"ok": False, "error": why}
    comment = (comment or "").strip()[:MAX_COMMENT]
    if decision == "send_back":
        if reason_code not in SEND_BACK_CODES:
            return {"ok": False, "error": "Pick a send-back reason code (SOP-MDM-011 Table 4-1)."}
        if len(comment) < 5:
            return {"ok": False, "error": "Tell the requester exactly what to fix (a short comment)."}
    plan = _plan(scope, data, decision)
    if decision == "approve" and plan["next"]["to"] == "step" and not plan["next"].get("holder_id"):
        return {"ok": False, "error": f"Nobody is set up for the next step ({plan['next']['step_label']}); contact the MDM team."}
    chk = checklist.check(data)
    gaps = 0 if not chk or chk["complete"] else len(chk["missing_docs"]) + len(chk["problem_docs"]) + len(chk["missing_fields"])
    plan.update(reason_code=reason_code, reason=SEND_BACK_CODES.get(reason_code or ""), comment=comment or None, gaps=gaps)
    aid = "a_" + secrets.token_hex(8)
    expires = clock.now() + timedelta(seconds=get_settings().action_ttl_s)
    with connect() as conn:
        conn.execute("""INSERT INTO action (action_id, kind, cr_id, payload, created_by, created_at, expires_at)
                        VALUES (%s,%s,%s,%s,%s,%s,%s)""", (aid, decision, cr_id, Jsonb(plan), scope.user_id, clock.now(), expires))
    return {"ok": True, "action_id": aid, "expires_at": expires.isoformat(), "plan": plan, "source": SOURCE}


def confirm(scope: Scope, a: dict) -> dict:
    """Called by service.confirm for an approve / send_back action that is pending and not expired."""
    p, aid = a["payload"], a["action_id"]
    data = get_cr(scope, a["cr_id"])
    why = eligible(scope, data["cr"]) if data else "not visible"
    if not why and (data["cr"]["current_step"] != p["step_no"] or data["cr"]["current_holder_id"] != p["holder_id"]):
        why = "the batch moved since the preview"
    if why:
        with connect() as conn:
            conn.execute("UPDATE action SET state='failed', result=%s WHERE action_id=%s", (Jsonb({"reason": why}), aid))
        return {"ok": False, "status": 409, "text": f"Nothing changed: {why}."}
    cr, now, nxt = data["cr"], clock.now(), p["next"]
    with connect() as conn:
        if p["decision"] == "send_back":
            conn.execute("""UPDATE mdg_cr_step SET state='sent_back', acted_by_id=%s, acted_at=%s, reason_code=%s, comment=%s
                            WHERE cr_id=%s AND seq=%s""", (scope.user_id, now, p["reason_code"], p["comment"], cr["cr_id"], p["seq"]))
            conn.execute("""UPDATE mdg_change_request SET status='sent_back', current_approver_id=NULL, current_holder_id=%s,
                            current_holder_is_delegate=false, pending_since=%s, last_action_at=%s, sendback_count=sendback_count+1
                            WHERE cr_id=%s""", (cr["requester_id"], now, now, cr["cr_id"]))
            to, subject = cr["requester_id"], f"Sent back ({p['reason_code']}): {cr['cr_id']} — {cr['vendor_name']}"
            body = f"{scope.name} sent {cr['cr_id']} back at '{p['step_label']}'.\nReason: {p['reason_code']} {p['reason']}\n{p['comment']}"
            text = f"Sent back to {nxt['name']} with {p['reason_code']} ({p['reason']})."
        else:
            conn.execute("""UPDATE mdg_cr_step SET state='approved', acted_by_id=%s, acted_at=%s, comment=%s
                            WHERE cr_id=%s AND seq=%s""", (scope.user_id, now, p["comment"], cr["cr_id"], p["seq"]))
            if nxt["to"] == "close":
                conn.execute("""UPDATE mdg_change_request SET status='closed', closed_at=%s, current_approver_id=NULL,
                                current_holder_id=NULL, current_holder_is_delegate=false, pending_since=NULL, last_action_at=%s
                                WHERE cr_id=%s""", (now, now, cr["cr_id"]))
                to, subject, text = cr["requester_id"], f"Closed: {cr['cr_id']} — {cr['vendor_name']}", "Approved. This was the last step, so the batch is closed."
                body = f"{cr['cr_id']} completed its last step ({p['step_label']}) and is closed."
            else:
                conn.execute("""UPDATE mdg_cr_step SET state='pending', entered_at=%s, approver_id=%s WHERE cr_id=%s AND seq=%s""",
                             (now, nxt["approver_id"], cr["cr_id"], nxt["seq"]))
                conn.execute("""UPDATE mdg_change_request SET current_step=%s, current_step_label=%s, current_approver_id=%s,
                                current_holder_id=%s, current_holder_is_delegate=%s, pending_since=%s, last_action_at=%s
                                WHERE cr_id=%s""", (nxt["step_no"], nxt["step_label"], nxt["approver_id"], nxt["holder_id"],
                                                    nxt["delegate"], now, now, cr["cr_id"]))
                to, subject = nxt["holder_id"], f"For your approval: {cr['cr_id']} — {cr['vendor_name']}"
                body = f"{scope.name} approved '{p['step_label']}'. {cr['cr_id']} is now waiting on you at '{nxt['step_label']}'."
                text = f"Approved. It now goes to {nxt['name']} ({nxt['step_label']})."
        conn.execute("""INSERT INTO notification_outbox (kind, to_user, cc, subject, body, created_at, action_id)
                        VALUES (%s,%s,'{}',%s,%s,%s,%s)""", (p["decision"], to, subject, body, now, aid))
        result = {"ui": {"type": "action_result", "action_id": aid, "ok": True, "kind": p["decision"], "cr_id": cr["cr_id"], "text": text}}
        conn.execute("UPDATE action SET state='confirmed', result=%s WHERE action_id=%s", (Jsonb(result), aid))
    return {"ok": True, **result}
