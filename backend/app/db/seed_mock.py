"""Load data/mock/*.json into the mdg_* tables (replacing existing mock data). A change-request row is a batch.

All dates/timestamps are shifted by a whole number of weeks so that the generator's as_of lands in the current week
(weekdays stay weekdays; the demo always looks "live"). Override with --shift-days N.

Usage:  python -m app.db.seed_mock [--shift-days N]
"""
from __future__ import annotations

import argparse
import json
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from psycopg.types.json import Jsonb

from app.config import REPO_ROOT
from app.db.pg import connect, migrate

MOCK = REPO_ROOT / "data" / "mock"
IST = timezone(timedelta(hours=5, minutes=30))

TS_FIELDS = {"created_at", "submitted_at", "pending_since", "last_action_at", "closed_at", "cooling_period_until",
             "entered_at", "acted_at", "sent_at", "raised_at"}
DATE_FIELDS = {"on_leave_from", "on_leave_to", "valid_from", "valid_to", "blocked_on", "created_on"}


def load(name: str):
    return json.loads((MOCK / name).read_text(encoding="utf-8"))


def compute_shift(as_of: datetime, now: datetime | None = None) -> timedelta:
    now = now or datetime.now(IST)
    weeks = (now - as_of).days // 7
    return timedelta(weeks=weeks)


def shift_row(row: dict, delta: timedelta) -> dict:
    out = dict(row)
    for k, v in row.items():
        if v is None:
            continue
        if k in TS_FIELDS:
            out[k] = datetime.fromisoformat(v) + delta
        elif k in DATE_FIELDS:
            out[k] = date.fromisoformat(v) + delta
    return out


def insert(cur, table: str, rows: list[dict], cols: list[str]):
    if not rows:
        return
    sql = f"INSERT INTO {table} ({', '.join(cols)}) VALUES ({', '.join(['%s'] * len(cols))})"
    cur.executemany(sql, [[r.get(c) for c in cols] for r in rows])


def seed(shift_days: int | None = None) -> dict:
    meta = load("meta.json")
    as_of = datetime.fromisoformat(meta["as_of"])
    delta = timedelta(days=shift_days) if shift_days is not None else compute_shift(as_of)
    data = {n: [shift_row(r, delta) for r in load(f"{n}.json")] for n in
            ("users", "delegations", "vendors", "change_requests", "cr_steps", "cr_documents", "cr_fields", "reminders",
             "escalations")}
    with connect() as conn, conn.cursor() as cur:
        cur.execute("TRUNCATE mdg_escalation, mdg_reminder, mdg_cr_field, mdg_cr_document, mdg_cr_step, mdg_change_request, "
                    "mdg_vendor, mdg_delegation, notification_outbox, action, mdg_user CASCADE")
        insert(cur, "mdg_user", data["users"], ["user_id", "name", "email", "role", "title", "department", "plant",
               "state_code", "manager_id", "approver_roles", "finance_level", "procurement_cell", "on_leave_from", "on_leave_to"])
        insert(cur, "mdg_delegation", data["delegations"], ["delegation_id", "delegator_id", "delegate_id", "valid_from",
               "valid_to", "reason", "profile"])
        insert(cur, "mdg_vendor", data["vendors"], ["vendor_ref", "vendor_code", "name", "vendor_type", "vendor_type_label",
               "account_group", "state_code", "city", "postal_code", "country", "currency", "pan", "pan_masked", "gstin",
               "gst_category", "msme", "msme_category", "udyam_no", "aadhaar_last4", "bank_key", "bank_name", "bank_account",
               "bank_account_masked", "annual_spend_inr", "spend_band", "payment_terms_days", "status", "block_reason",
               "blocked_on", "created_on"])
        insert(cur, "mdg_change_request", data["change_requests"], ["cr_id", "cr_type", "change_type", "change_type_label",
               "vendor_code", "vendor_name", "vendor_type", "vendor_type_label", "state_code", "annual_spend_inr", "spend_band",
               "requester_id", "created_at", "submitted_at", "priority", "status", "current_step", "current_step_label",
               "current_approver_id", "current_holder_id", "current_holder_is_delegate", "pending_since", "last_action_at",
               "closed_at", "cooling_period_until", "rule_ref", "approval_route", "non_delegable_steps", "block_reason",
               "justification", "sendback_count", "master_entity", "company"])
        insert(cur, "mdg_cr_step", data["cr_steps"], ["cr_id", "seq", "step_no", "step_role", "step_label", "finance_level",
               "approver_id", "acted_by_id", "delegation_id", "state", "entered_at", "acted_at", "comment", "reason_code"])
        insert(cur, "mdg_cr_document", data["cr_documents"], ["cr_id", "doc_type", "doc_name", "uploaded_by", "file_name", "status"])
        insert(cur, "mdg_cr_field", data["cr_fields"], ["cr_id", "attribute_group", "field", "value", "old_value"])
        insert(cur, "mdg_reminder", data["reminders"], ["reminder_id", "cr_id", "step_no", "sent_by", "sent_to", "sent_at", "channel"])
        insert(cur, "mdg_escalation", data["escalations"], ["escalation_id", "cr_id", "step_no", "level", "raised_by",
               "escalated_to", "cc", "reason", "raised_at"])
        info = {"as_of_original": meta["as_of"], "shift_days": delta.days, "as_of_effective": (as_of + delta).isoformat(),
                "seeded_at": datetime.now(IST).isoformat(timespec="seconds"),
                "counts": {k: len(v) for k, v in data.items()}}
        cur.execute("INSERT INTO app_meta(key, value) VALUES ('mock_seed', %s) "
                    "ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value", [Jsonb(info)])
    from app.auth import ensure_accounts
    info["accounts"] = ensure_accounts()       # demo passwords for seeded users; self-registered users come back
    return info


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--shift-days", type=int, default=None)
    args = ap.parse_args()
    migrate()
    print(json.dumps(seed(args.shift_days), indent=1))
