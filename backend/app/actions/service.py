"""Send reminder / escalate (ARCHITECTURE.md §8; rules = SOP-MDM-011 Table 6-1 + bullets under it).

propose -> frozen `action` row (recipients, message, expiry) -> action_preview card -> user clicks Confirm ->
POST /api/actions/{id}/confirm re-runs eligibility with the confirming user's scope -> writes mdg_reminder /
mdg_escalation + notification_outbox -> action_result card. The model never writes anything.
"""
from __future__ import annotations

import secrets
from dataclasses import dataclass, field
from datetime import timedelta

from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from app import clock
from app.config import get_settings
from app.db.pg import connect
from app.scope import Scope
from app.tracking.queries import get_cr

SOURCE = "SOP-MDM-011 Table 6-1"
MAX_REASON = 300


@dataclass
class Eligibility:
    kind: str
    ok: bool
    reason: str = ""
    level: int | None = None
    to: list[dict] = field(default_factory=list)       # [{user_id, name, title}]
    cc: list[dict] = field(default_factory=list)
    step_no: int | None = None
    source: str = SOURCE

    def public(self) -> dict:
        return {"kind": self.kind, "enabled": self.ok, "reason": self.reason or None, "level": self.level}


def _u(conn, uid):
    if not uid:
        return None
    return conn.execute("SELECT user_id, name, title, manager_id, on_leave_from, on_leave_to FROM mdg_user WHERE user_id=%s",
                        (uid,)).fetchone()


def _title_user(conn, pattern: str):
    return conn.execute("SELECT user_id, name, title FROM mdg_user WHERE title ILIKE %s ORDER BY user_id LIMIT 1",
                        (pattern,)).fetchone()


def _pub(u) -> dict:
    return {"user_id": u["user_id"], "name": u["name"], "title": u["title"]}


def check(scope: Scope, data: dict, kind: str) -> Eligibility:
    cr = data["cr"]
    s = get_settings()
    now = clock.now()
    e = Eligibility(kind, False, step_no=cr["current_step"])
    if cr["status"] != "in_approval" or not cr["current_holder_id"]:
        e.reason = "Only a batch that is in progress with a current approver can be reminded or escalated."
        return e
    is_requester = cr["requester_id"] == scope.user_id
    if scope.user_id in (cr["current_holder_id"], cr["current_approver_id"]):
        e.reason = "This step is pending with you, so you cannot remind or escalate it."
        return e
    if kind == "remind":
        if not (is_requester or scope.role == "mdm_team"):
            e.reason = "Only the requester of this batch or the MDM team can send a reminder."
            return e
        step_reminders = [r for r in data["reminders"] if r["step_no"] == cr["current_step"]]
        last = max((r["sent_at"] for r in step_reminders), default=None)
        if last and now - last < timedelta(hours=s.reminder_cooldown_h):
            nxt = last + timedelta(hours=s.reminder_cooldown_h)
            e.reason = (f"A reminder for this step was already sent at {last.astimezone(clock.IST):%d %b %H:%M}; "
                        f"the next one is allowed after {nxt.astimezone(clock.IST):%d %b %H:%M} (one per step per 24 hours).")
            return e
        with connect() as conn:
            conn.row_factory = dict_row
            holder = _u(conn, cr["current_holder_id"])
        e.ok, e.to = True, [_pub(holder)]
        return e
    # escalation
    if not (is_requester or scope.role == "mdm_team"):
        e.reason = "Only the requester of this batch or the MDM team can escalate."
        return e
    with connect() as conn:
        conn.row_factory = dict_row
        approver = _u(conn, cr["current_approver_id"])
        since = cr["pending_since"]
        wd = clock.working_days_between(since, now) if since else 0
        step_esc = [x for x in data["escalations"] if x["step_no"] == cr["current_step"] and x["raised_at"] >= since]
        level = 1 + max((x["level"] for x in step_esc), default=0)
        on_leave = approver and approver["on_leave_from"] and approver["on_leave_from"] <= now.date() <= approver["on_leave_to"]
        if on_leave and not cr["current_holder_is_delegate"]:
            e.reason = (f"{approver['name']} is on leave with no delegate. Per SOP-MDM-011 §6, the MDM team reassigns the "
                        "work item to the approver's manager (SOP-MDM-005 §5.3) instead of escalating.")
            return e
        if level == 1:
            reminded = any(r["step_no"] == cr["current_step"] and r["sent_at"] >= since for r in data["reminders"])
            if wd < s.escalate_after_days:
                e.reason = f"Escalation is allowed after {s.escalate_after_days} working days at the same step (pending {wd} so far)."
                return e
            if not reminded:
                e.reason = "Send at least one reminder for this step before escalating."
                return e
            mgr = _u(conn, approver["manager_id"]) if approver else None
            if not mgr:
                e.reason = "The current approver has no manager on record; contact the MDM team."
                return e
            lead = _title_user(conn, "%Validator lead%")
            e.ok, e.level, e.to, e.cc = True, 1, [_pub(mgr)], [_pub(lead)] if lead else []
            return e
        if level == 2:
            if scope.role != "mdm_team":
                e.reason = "Already escalated (level 1). Level 2 escalation is for the MDM team only."
                return e
            l1 = max(x["raised_at"] for x in step_esc)
            if clock.working_days_between(l1, now) < s.escalate_after_days:
                e.reason = f"Level 2 is allowed {s.escalate_after_days} working days after the level 1 escalation."
                return e
            head = _title_user(conn, "Head – Master Data%")
            pe = _title_user(conn, "Head – Procurement Excellence%")
            e.ok, e.level, e.to, e.cc = True, 2, [_pub(head)], [_pub(pe)] if pe else []
            return e
        e.reason = "This step has already been escalated to the highest level."
        return e


def _message(kind: str, cr: dict, e: Eligibility, sender: Scope, reason: str | None) -> tuple[str, str]:
    what = f"{cr['cr_id']} — {cr['change_type_label']}: {cr['vendor_name']}"
    if kind == "remind":
        return (f"Reminder: {what} is waiting for your approval",
                f"Hello {e.to[0]['name']},\n\n{what} has been pending with you at step "
                f"'{cr['current_step_label']}'. Please review it in the MDM tool (View Workflow Activities).\n\nSent by {sender.name} via MDM Copilot.")
    return (f"Escalation (level {e.level}): {what}",
            f"Hello {e.to[0]['name']},\n\n{what} has been pending at step '{cr['current_step_label']}'.\n"
            f"Reason: {reason}\n\nRaised by {sender.name} via MDM Copilot ({SOURCE}).")


def propose(scope: Scope, cr_id: str, kind: str, reason: str | None = None) -> dict:
    data = get_cr(scope, cr_id)
    if not data:
        return {"ok": False, "error": f"{cr_id} was not found or is not visible to you."}
    e = check(scope, data, kind)
    if not e.ok:
        return {"ok": False, "error": e.reason, "eligibility": e.public()}
    if kind == "escalate":
        reason = (reason or "").strip()
        if not reason:
            return {"ok": False, "need_reason": True,
                    "error": "An escalation needs a short business-impact reason (max 300 characters)."}
        reason = reason[:MAX_REASON]
    cr = data["cr"]
    subject, body = _message(kind, cr, e, scope, reason)
    aid = "a_" + secrets.token_hex(8)
    expires = clock.now() + timedelta(seconds=get_settings().action_ttl_s)
    payload = {"cr_id": cr_id, "step_no": e.step_no, "level": e.level, "to": e.to, "cc": e.cc, "subject": subject,
               "body": body, "reason": reason}
    with connect() as conn:
        conn.execute("""INSERT INTO action (action_id, kind, cr_id, payload, created_by, created_at, expires_at)
                        VALUES (%s,%s,%s,%s,%s,%s,%s)""", (aid, kind, cr_id, Jsonb(payload), scope.user_id, clock.now(), expires))
    return {"ok": True, "ui": {"type": "action_preview", "action_id": aid, "kind": kind, "cr_id": cr_id,
                               "level": e.level, "to": [u["name"] + f" ({u['title']})" for u in e.to],
                               "cc": [u["name"] + f" ({u['title']})" for u in e.cc], "subject": subject,
                               "message": body, "expires_at": expires.isoformat(), "source": SOURCE}}


def confirm(scope: Scope, action_id: str) -> dict:
    with connect() as conn:
        conn.row_factory = dict_row
        a = conn.execute("SELECT * FROM action WHERE action_id=%s FOR UPDATE", (action_id,)).fetchone()
        if not a or a["created_by"] != scope.user_id:
            return {"ok": False, "status": 404, "text": "Action not found."}
        if a["state"] == "confirmed":
            return {"ok": True, **(a["result"] or {})}                     # idempotent
        if a["state"] != "pending":
            return {"ok": False, "status": 409, "text": f"This action was {a['state']}."}
        if a["expires_at"] < clock.now():
            conn.execute("UPDATE action SET state='expired' WHERE action_id=%s", (action_id,))
            return {"ok": False, "status": 410, "text": "This preview expired. Ask again to get a fresh one."}
    if a["kind"] in ("approve", "send_back"):                       # step decisions: app/actions/decide.py
        from app.actions import decide
        return decide.confirm(scope, a)
    data = get_cr(scope, a["cr_id"])
    e = check(scope, data, a["kind"]) if data else None
    p = a["payload"]
    if not e or not e.ok or e.step_no != p["step_no"] or [u["user_id"] for u in e.to] != [u["user_id"] for u in p["to"]]:
        with connect() as conn:
            conn.execute("UPDATE action SET state='failed', result=%s WHERE action_id=%s",
                         (Jsonb({"reason": e.reason if e else "not visible"}), action_id))
        return {"ok": False, "status": 409, "text": "Not sent: the batch changed since the preview. " + (e.reason if e else "")}
    now = clock.now()
    with connect() as conn:
        if a["kind"] == "remind":
            conn.execute("""INSERT INTO mdg_reminder (reminder_id, cr_id, step_no, sent_by, sent_to, sent_at, channel, action_id)
                            VALUES (%s,%s,%s,%s,%s,%s,'MDM Copilot',%s)""",
                         ("RC" + secrets.token_hex(4), a["cr_id"], p["step_no"], scope.user_id, p["to"][0]["user_id"], now,
                          action_id))
        else:
            conn.execute("""INSERT INTO mdg_escalation (escalation_id, cr_id, step_no, level, raised_by, escalated_to, cc,
                            reason, raised_at, action_id) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                         ("EC" + secrets.token_hex(4), a["cr_id"], p["step_no"], p["level"], scope.user_id,
                          p["to"][0]["user_id"], [u["user_id"] for u in p["cc"]], p["reason"], now, action_id))
        conn.execute("""INSERT INTO notification_outbox (kind, to_user, cc, subject, body, created_at, action_id)
                        VALUES (%s,%s,%s,%s,%s,%s,%s)""",
                     (a["kind"], p["to"][0]["user_id"], [u["user_id"] for u in p["cc"]], p["subject"], p["body"], now, action_id))
        verb = "Reminder sent" if a["kind"] == "remind" else f"Escalation (level {p['level']}) sent"
        result = {"ui": {"type": "action_result", "action_id": action_id, "ok": True, "kind": a["kind"], "cr_id": a["cr_id"],
                         "text": f"{verb} to {p['to'][0]['name']} at {now:%H:%M}"
                                 + (f", copy to {', '.join(u['name'] for u in p['cc'])}" if p["cc"] else "") + "."}}
        conn.execute("UPDATE action SET state='confirmed', result=%s WHERE action_id=%s", (Jsonb(result), action_id))
    return {"ok": True, **result}


def cancel(scope: Scope, action_id: str) -> dict:
    with connect() as conn:
        n = conn.execute("UPDATE action SET state='cancelled' WHERE action_id=%s AND created_by=%s AND state='pending'",
                         (action_id, scope.user_id)).rowcount
    return {"ok": bool(n), "ui": {"type": "action_result", "action_id": action_id, "ok": False,
                                  "text": "Cancelled — nothing was sent." if n else "Nothing to cancel."}}
