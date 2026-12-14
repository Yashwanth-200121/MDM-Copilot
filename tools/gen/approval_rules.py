"""Approval rules read from the ground truth of SOP-MDM-005 Table 4-1 (and procurement cells from SOP-MDM-006).

Used by the mock CR generator now and mirrored later by backend/app/kg/extract.py, so CR workflow steps in the
mock data can never disagree with what the SOP says.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from common import TRUTH_DIR, iter_tables, load_doc, plain

CHANGE_TYPES = {
    "Vendor creation": "CREATE",
    "Bank details change": "BANK_CHANGE",
    "Address change – same state": "ADDR_SAME_STATE",
    "Address change – different state": "ADDR_STATE_CHANGE",
    "GSTIN update / addition": "GST_CHANGE",
    "Legal name change": "NAME_CHANGE",
    "MSME / Udyam status update": "MSME_UPDATE",
    "Contact details change": "CONTACT_CHANGE",
    "Payment terms change": "PAYMENT_TERMS",
    "Company code / purchasing org extension": "EXTEND",
    "Block / deactivation": "BLOCK",
    "Unblock / reactivation": "UNBLOCK",
}
CHANGE_LABEL = {v: k for k, v in CHANGE_TYPES.items()}

VENDOR_TYPES = {
    "DOM_GOODS": "Domestic – Goods",
    "DOM_SERV": "Domestic – Services",
    "MSME": "MSME (Udyam registered)",
    "INDIV": "Individual / Proprietor",
    "IMPORT": "Import / Foreign",
    "ONE_TIME": "One-time vendor",
    "GOVT": "Government / PSU",
}
_LABEL_TO_VT = {v: k for k, v in VENDOR_TYPES.items()}
DOMESTIC = {"DOM_GOODS", "DOM_SERV", "MSME", "INDIV", "GOVT"}
ALL_TYPES = set(VENDOR_TYPES)

STEP_ROLES = ["hod", "procurement_head", "finance", "validator", "uploader"]
# slot names as in the MDM tool workflow: CREATOR -> APPROVER -> APPROVER1 -> APPROVER2 -> VALIDATOR -> UPLOADER
STEP_LABELS = {"hod": "Approver (HOD)", "procurement_head": "Approver1 (Procurement Head)",
               "finance": "Approver2 (Finance)", "validator": "Validator (MDM)", "uploader": "Uploader (MDM)"}
LAKH = 100_000


@dataclass
class Rule:
    change_type: str
    vendor_types: set[str]
    min_spend: int | None      # inclusive
    max_spend: int | None      # exclusive
    permitted: bool
    steps: list[tuple[int, str, str | None]]   # (step_no, role, level) level FE/FC for finance
    non_delegable_steps: set[int]
    row_index: int
    notes: str


def _vendor_set(label: str) -> set[str]:
    label = plain(label).rstrip("abcdefghij").strip()
    if label == "All vendor types":
        return set(ALL_TYPES)
    if label == "All domestic vendor types":
        return set(DOMESTIC)
    return {_LABEL_TO_VT[label]}


def _band(label: str) -> tuple[int | None, int | None]:
    label = plain(label)
    if label == "Any":
        return None, None
    m = re.match(r"([<≥])\s*₹(\d+) lakh", label)
    assert m, label
    amt = int(m.group(2)) * LAKH
    return (None, amt) if m.group(1) == "<" else (amt, None)


def _delegation(cell: str, n_steps_present: list[int]) -> set[int]:
    c = re.sub(r"\^\([a-z]\)", "", cell).strip()
    if c.startswith("No"):
        return set(n_steps_present)
    m = re.search(r"except step (\d)", c)
    return {int(m.group(1))} if m else set()


def load_rules() -> list[Rule]:
    doc = load_doc(TRUTH_DIR / "SOP-MDM-005.yaml")
    table = next(t for _, t in iter_tables(doc) if t["id"] == "4-1")
    rules = []
    for i, r in enumerate(table["rows"]):
        ct = CHANGE_TYPES[r[0]]
        lo, hi = _band(r[2])
        permitted = not plain(r[3]).startswith("N/A")
        steps = []
        if permitted:
            for n, (role, cell) in enumerate(zip(STEP_ROLES, r[3:8]), start=1):
                v = plain(cell).strip()
                if v == "—":
                    continue
                steps.append((n, role, v if role == "finance" else None))
        nd = _delegation(r[8], [s[0] for s in steps]) if permitted else set()
        rules.append(Rule(ct, _vendor_set(r[1]), lo, hi, permitted, steps, nd, i, plain(r[9])))
    return rules


def find_rule(rules: list[Rule], change_type: str, vendor_type: str, annual_spend: int) -> Rule:
    for r in rules:
        if r.change_type != change_type or vendor_type not in r.vendor_types:
            continue
        if r.min_spend is not None and annual_spend < r.min_spend:
            continue
        if r.max_spend is not None and annual_spend >= r.max_spend:
            continue
        return r
    raise LookupError(f"no rule for {change_type}/{vendor_type}/{annual_spend}")


def procurement_cells() -> dict[str, dict]:
    """state code -> {name, gst_code, cell} from SOP-MDM-006 Table 4-1."""
    doc = load_doc(TRUTH_DIR / "SOP-MDM-006.yaml")
    t = next(t for _, t in iter_tables(doc) if t["id"] == "4-1")
    return {r[1]: {"name": r[0], "gst_code": r[2], "cell": r[3]} for r in t["rows"]}


if __name__ == "__main__":
    for rule in load_rules():
        print(rule.change_type, sorted(rule.vendor_types), rule.min_spend, rule.max_spend, rule.permitted,
              rule.steps, rule.non_delegable_steps)
