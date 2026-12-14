"""Consistency checks for data/mock against the SOP ground truth. Exit code 1 on any violation."""
from __future__ import annotations

import json
import sys
from collections import defaultdict
from datetime import date, datetime, timedelta

from approval_rules import find_rule, load_rules, procurement_cells
from common import ROOT
from gen_mock_crs import gstin_checksum, working_days_between

M = ROOT / "data" / "mock"


def load(name):
    return json.loads((M / name).read_text(encoding="utf-8"))


def main():
    errs: list[str] = []
    meta, users, crs, steps = load("meta.json"), load("users.json"), load("change_requests.json"), load("cr_steps.json")
    vendors, rem, esc, dels = load("vendors.json"), load("reminders.json"), load("escalations.json"), load("delegations.json")
    as_of = datetime.fromisoformat(meta["as_of"])
    U = {u["user_id"]: u for u in users}
    rules = load_rules()
    cells = procurement_cells()
    by_cr = defaultdict(list)
    for s in steps:
        by_cr[s["cr_id"]].append(s)
    vend_by_name = {v["name"]: v for v in vendors}
    summary = (M / "SUMMARY.md").read_text(encoding="utf-8")
    gap_part = summary.split("## Deliberately incomplete batches", 1)[1].split("## Security", 1)[0]
    gap_ids = {ln.split("|")[1].strip() for ln in gap_part.splitlines() if ln.startswith("| BATCH-")}

    def deleg_ok(approver, actor, at):
        for d in dels:
            if d["delegator_id"] == approver and d["delegate_id"] == actor and \
                    date.fromisoformat(d["valid_from"]) <= at.date() <= date.fromisoformat(d["valid_to"]):
                return True
        return False

    for c in crs:
        cid = c["cr_id"]
        v = vend_by_name.get(c["vendor_name"])
        if v is None:
            errs.append(f"{cid}: vendor {c['vendor_name']} missing")
            continue
        rule = find_rule(rules, c["change_type"], c["vendor_type"], c["annual_spend_inr"])
        route = [s for s in rule.steps]
        ss = sorted(by_cr[cid], key=lambda s: s["seq"])
        if c["status"] == "draft":
            if ss:
                errs.append(f"{cid}: draft with steps")
            continue
        wf = [s for s in ss if s["step_no"] > 0]
        # route order (ignoring repeated rows after send-back)
        seen = []
        for s in wf:
            if not seen or seen[-1] != s["step_no"]:
                seen.append(s["step_no"])
        if c["status"] not in ("withdrawn", "submitted") and seen != [r[0] for r in route]:
            errs.append(f"{cid}: steps {seen} != route {[r[0] for r in route]}")
        pending = [s for s in wf if s["state"] == "pending"]
        if c["status"] == "in_approval":
            if len(pending) != 1:
                errs.append(f"{cid}: in_approval with {len(pending)} pending steps")
            elif pending[0]["step_no"] != c["current_step"] or pending[0]["approver_id"] != c["current_approver_id"]:
                errs.append(f"{cid}: current step/approver mismatch")
        elif pending:
            errs.append(f"{cid}: status {c['status']} has pending step")
        if c["status"] == "closed" and any(s["state"] not in ("approved", "sent_back") for s in wf):
            errs.append(f"{cid}: closed but not all steps approved")
        if c["status"] == "closed" and c["change_type"] == "CREATE" and not c["vendor_code"]:
            errs.append(f"{cid}: closed creation without vendor code")
        if wf and c["status"] == "closed" and wf[-1]["step_role"] != "uploader":
            errs.append(f"{cid}: closed but last step is not the Uploader")
        # the Validator would not pass a batch with gaps
        if any(s["step_role"] == "validator" and s["state"] == "approved" for s in wf):
            if cid in gap_ids:
                errs.append(f"{cid}: incomplete batch passed the Validator")
        last = None
        approvers_acted = []
        for s in ss:
            for k in ("entered_at", "acted_at"):
                if s[k] and datetime.fromisoformat(s[k]) > as_of:
                    errs.append(f"{cid}: {k} in the future")
            if s["acted_at"]:
                t = datetime.fromisoformat(s["acted_at"])
                if last and t < last:
                    errs.append(f"{cid}: seq {s['seq']} acted before previous")
                last = t
            if s["step_no"] > 0 and s["state"] in ("approved", "sent_back", "rejected"):
                if s["approver_id"] == c["requester_id"] or s["acted_by_id"] == c["requester_id"]:
                    errs.append(f"{cid}: requester approved own batch")
                if s["acted_by_id"] != s["approver_id"]:
                    if s["step_no"] in c["non_delegable_steps"]:
                        errs.append(f"{cid}: non-delegable step {s['step_no']} acted by delegate")
                    if not deleg_ok(s["approver_id"], s["acted_by_id"], datetime.fromisoformat(s["acted_at"])):
                        errs.append(f"{cid}: acted_by {s['acted_by_id']} not a valid delegate")
                if s["state"] == "approved":
                    approvers_acted.append((s["step_no"], s["acted_by_id"]))
                role = s["step_role"]
                ap = U[s["approver_id"]]
                if role not in ap["approver_roles"]:
                    errs.append(f"{cid}: {ap['name']} lacks role {role}")
                if role == "procurement_head" and v.get("state_code") and ap["procurement_cell"] != cells[v["state_code"]]["cell"]:
                    errs.append(f"{cid}: wrong procurement cell")
                if role == "finance" and s["finance_level"] == "FC" and ap["finance_level"] != "FC":
                    errs.append(f"{cid}: FC step approved by FE")
        actors = [a for _, a in approvers_acted]
        if len(set((n, a) for n, a in approvers_acted)) != len(approvers_acted) or \
                len({a for a in actors}) != len({n for n, _ in approvers_acted}):
            errs.append(f"{cid}: same person approved more than one step")
    # vendors
    for v in vendors:
        g = v.get("gstin")
        if g:
            if gstin_checksum(g[:14]) != g[14]:
                errs.append(f"{v['vendor_ref']}: GSTIN checksum")
            if g[:2] != cells[v["state_code"]]["gst_code"]:
                errs.append(f"{v['vendor_ref']}: GSTIN state code")
            if g[2:12] != v["pan"]:
                errs.append(f"{v['vendor_ref']}: GSTIN/PAN mismatch")
        if v["msme"] and v["payment_terms_days"] > 45:
            errs.append(f"{v['vendor_ref']}: MSME terms > 45")
        if v.get("aadhaar_last4") and len(v["aadhaar_last4"]) != 4:
            errs.append(f"{v['vendor_ref']}: aadhaar")
    # reminders: <= 1 per step per 24h, after pending_since
    crmap = {c["cr_id"]: c for c in crs}
    rem_by = defaultdict(list)
    for r in rem:
        rem_by[(r["cr_id"], r["step_no"])].append(datetime.fromisoformat(r["sent_at"]))
        c = crmap[r["cr_id"]]
        if c["pending_since"] and datetime.fromisoformat(r["sent_at"]) < datetime.fromisoformat(c["pending_since"]):
            errs.append(f"{r['cr_id']}: reminder before pending")
    for k, ts in rem_by.items():
        ts.sort()
        for a, b in zip(ts, ts[1:]):
            if b - a < timedelta(hours=24):
                errs.append(f"{k}: two reminders within 24h")
    for e in esc:
        c = crmap[e["cr_id"]]
        rs = [t for t in rem_by[(e["cr_id"], e["step_no"])] if t <= datetime.fromisoformat(e["raised_at"])]
        if not rs:
            errs.append(f"{e['cr_id']}: escalation without prior reminder")
        if working_days_between(datetime.fromisoformat(c["pending_since"]), datetime.fromisoformat(e["raised_at"])) < 5:
            errs.append(f"{e['cr_id']}: escalated before 5 working days")
    if errs:
        print("\n".join(errs[:80]))
        print(f"{len(errs)} problems")
        sys.exit(1)
    print(f"OK: {len(crs)} batches, {len(steps)} steps, {len(vendors)} vendors consistent with SOP-MDM-005/006/011")


if __name__ == "__main__":
    main()
