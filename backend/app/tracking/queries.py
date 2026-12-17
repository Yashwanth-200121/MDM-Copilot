"""Batch (request) lookups (ARCHITECTURE.md §5). A batch is stored as an mdg_change_request row; cr_id holds the batch
ID. Role scope is applied in SQL from the signed Scope — never from model text. A batch the caller may not see is
reported exactly like a batch that does not exist (no existence leak)."""
from __future__ import annotations

import re

from psycopg.rows import dict_row

from app.db.pg import connect
from app.scope import Scope

# BATCH-2026-003872, batch 2026-3872, CR-2026-003872 (old wording) ...
BATCH_ID_RE = re.compile(r"\b(?:BATCH|CR)[-\s]?(?:ID[-\s:#]*)?(\d{4})[-\s]?(\d{4,6})\b", re.I)
# ... or the short form users type: "batch 3872", "batch id 3872", "request no. 3872"
SHORT_ID_RE = re.compile(r"\b(?:batch|request|req)(?:[\s.]*(?:id|no|number|#))?[\s.:#-]*(\d{4,6})\b", re.I)
BATCH_YEAR = 2026          # year of the mock batch numbers (data/mock/meta.json as_of)
VENDOR_CODE_RE = re.compile(r"\bV\d{7}\b", re.I)
OPEN = ("in_approval", "sent_back", "draft")


def normalize_cr_id(text: str) -> list[str]:
    """Batch IDs mentioned in a message, normalised to BATCH-YYYY-NNNNNN."""
    text = text or ""
    ids = [f"BATCH-{a}-{int(b):06d}" for a, b in BATCH_ID_RE.findall(text)]
    if not ids:
        ids = [f"BATCH-{BATCH_YEAR}-{int(n):06d}" for n in SHORT_ID_RE.findall(text) if not n.startswith(str(BATCH_YEAR)) or len(n) < 6]
    return list(dict.fromkeys(ids))


def visible_sql(scope: Scope, alias: str = "cr") -> tuple[str, dict]:
    if scope.role == "mdm_team":
        return "TRUE", {}
    if scope.role == "approver":
        return (f"""({alias}.requester_id = %(me)s OR {alias}.current_holder_id = %(me)s OR {alias}.current_approver_id = %(me)s
                    OR EXISTS (SELECT 1 FROM mdg_cr_step s WHERE s.cr_id = {alias}.cr_id
                               AND (s.approver_id = %(me)s OR s.acted_by_id = %(me)s)))""", {"me": scope.user_id})
    return f"{alias}.requester_id = %(me)s", {"me": scope.user_id}


def _users(conn, ids) -> dict:
    ids = [i for i in set(ids) if i]
    if not ids:
        return {}
    rows = conn.execute("""SELECT user_id, name, title, role, manager_id, on_leave_from, on_leave_to
                           FROM mdg_user WHERE user_id = ANY(%s)""", (ids,)).fetchall()
    return {r["user_id"]: r for r in rows}


def get_cr(scope: Scope, cr_id: str) -> dict | None:
    where, p = visible_sql(scope)
    with connect() as conn:
        conn.row_factory = dict_row
        cr = conn.execute(f"SELECT cr.* FROM mdg_change_request cr WHERE cr.cr_id = %(id)s AND {where}",
                          {**p, "id": cr_id}).fetchone()
        if not cr:
            return None
        steps = conn.execute("SELECT * FROM mdg_cr_step WHERE cr_id=%s ORDER BY seq", (cr_id,)).fetchall()
        reminders = conn.execute("SELECT * FROM mdg_reminder WHERE cr_id=%s ORDER BY sent_at", (cr_id,)).fetchall()
        escalations = conn.execute("SELECT * FROM mdg_escalation WHERE cr_id=%s ORDER BY raised_at", (cr_id,)).fetchall()
        docs = conn.execute("SELECT doc_type, doc_name, uploaded_by, file_name, status FROM mdg_cr_document WHERE cr_id=%s ORDER BY id",
                            (cr_id,)).fetchall()
        fields = conn.execute("SELECT attribute_group, field, value, old_value FROM mdg_cr_field WHERE cr_id=%s", (cr_id,)).fetchall()
        vendor = None
        if cr["vendor_code"]:
            vendor = conn.execute("""SELECT vendor_code, name, status, pan_masked, bank_account_masked, gstin, gst_category, bank_key,
                                     bank_name, city, postal_code, state_code, country, currency, msme, msme_category, udyam_no,
                                     payment_terms_days, block_reason
                                     FROM mdg_vendor WHERE vendor_code=%s""", (cr["vendor_code"],)).fetchone()
        ids = [cr["requester_id"], cr["current_approver_id"], cr["current_holder_id"]]
        ids += [s["approver_id"] for s in steps] + [s["acted_by_id"] for s in steps]
        ids += [r["sent_by"] for r in reminders] + [r["sent_to"] for r in reminders]
        ids += [e["raised_by"] for e in escalations] + [e["escalated_to"] for e in escalations]
        users = _users(conn, ids)
        if cr["current_approver_id"] and cr["current_approver_id"] in users:
            ids2 = [users[cr["current_approver_id"]]["manager_id"]]
            users.update(_users(conn, ids2))
        delegation = None
        if cr["current_holder_is_delegate"]:
            delegation = conn.execute("""SELECT * FROM mdg_delegation WHERE delegator_id=%s AND delegate_id=%s
                                         ORDER BY valid_from DESC LIMIT 1""",
                                      (cr["current_approver_id"], cr["current_holder_id"])).fetchone()
    return {"cr": cr, "steps": steps, "reminders": reminders, "escalations": escalations, "documents": docs,
            "fields": fields, "vendor": vendor, "users": users, "delegation": delegation}


def list_crs(scope: Scope, mode: str = "auto", limit: int = 50) -> tuple[str, list[dict]]:
    """mode: auto | all | mine | pending_with_me | queue | open | drafts. Rows carry their step history (for SLA clocks)."""
    if mode == "auto":
        mode = {"requester": "mine", "approver": "pending_with_me", "mdm_team": "queue"}[scope.role]
    where, p = visible_sql(scope)
    p = {**p, "me": scope.user_id, "lim": limit}
    cond, title = {
        "mine": ("cr.requester_id = %(me)s", "Your batches"),
        # a requester holds the batches sent back to them for fixing
        "pending_with_me": ("cr.current_holder_id = %(me)s AND cr.status IN ('in_approval', 'sent_back')", "Pending with you"),
        "queue": ("cr.status = 'in_approval' AND EXISTS (SELECT 1 FROM mdg_cr_step q WHERE q.cr_id = cr.cr_id "
                  "AND q.step_no = cr.current_step AND q.state = 'pending' AND q.step_role IN ('validator','uploader'))",
                  "MDM queue (Validator and Uploader)"),
        "open": ("cr.status IN ('in_approval','sent_back')", "Open batches"),
        "drafts": ("cr.requester_id = %(me)s AND cr.status = 'draft'", "Your drafts"),
        # "All" in the workspace: only batches this person is part of (raised, holds now, or acted on / was routed
        # a step), for every role, so the MDM team sees their own work rather than the whole register
        "all": ("cr.status <> 'draft' AND (cr.requester_id = %(me)s OR cr.current_holder_id = %(me)s "
                "OR cr.current_approver_id = %(me)s OR EXISTS (SELECT 1 FROM mdg_cr_step s2 WHERE s2.cr_id = cr.cr_id "
                "AND (s2.approver_id = %(me)s OR s2.acted_by_id = %(me)s)))", "Your batches"),
    }[mode]
    with connect() as conn:
        conn.row_factory = dict_row
        rows = conn.execute(f"""
            SELECT cr.cr_id, cr.change_type_label, cr.vendor_name, cr.vendor_type_label, cr.state_code, cr.status,
                   cr.current_step_label, h.name AS holder, cr.current_holder_is_delegate, cr.pending_since,
                   cr.created_at, cr.closed_at, cr.submitted_at, cr.priority, r.name AS requester
            FROM mdg_change_request cr
            LEFT JOIN mdg_user h ON h.user_id = cr.current_holder_id
            JOIN mdg_user r ON r.user_id = cr.requester_id
            WHERE {where} AND {cond}
            ORDER BY (cr.status IN ('in_approval','sent_back')) DESC, cr.pending_since NULLS LAST, cr.created_at DESC
            LIMIT %(lim)s""", p).fetchall()
        steps = steps_for(conn, [r["cr_id"] for r in rows])
    for r in rows:
        r["steps"] = steps.get(r["cr_id"], [])
    return title, rows


def steps_for(conn, cr_ids: list[str]) -> dict[str, list[dict]]:
    """Workflow history of several batches (for the SLA clocks), keyed by batch ID."""
    out: dict[str, list[dict]] = {}
    if cr_ids:
        for s in conn.execute("""SELECT cr_id, seq, step_no, step_role, state, entered_at, acted_at FROM mdg_cr_step
                                 WHERE cr_id = ANY(%s) ORDER BY cr_id, seq""", (cr_ids,)).fetchall():
            out.setdefault(s["cr_id"], []).append(s)
    return out


def search_crs(scope: Scope, text: str, limit: int = 8) -> list[dict]:
    """Fuzzy vendor-name / vendor-code search within the caller's visible CRs."""
    where, p = visible_sql(scope)
    with connect() as conn:
        conn.row_factory = dict_row
        return conn.execute(f"""
            SELECT cr.cr_id, cr.vendor_name, cr.change_type_label, cr.status, cr.current_step_label, cr.created_at,
                   greatest(similarity(cr.vendor_name, %(q)s), word_similarity(%(q)s, cr.vendor_name)) AS sim
            FROM mdg_change_request cr
            WHERE {where} AND (cr.vendor_code = upper(%(q)s) OR word_similarity(%(q)s, cr.vendor_name) > 0.45)
            ORDER BY sim DESC, cr.created_at DESC LIMIT %(lim)s""", {**p, "q": text, "lim": limit}).fetchall()
