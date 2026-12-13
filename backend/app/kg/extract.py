"""Curated knowledge-graph facts extracted from the verified SOP tables (ARCHITECTURE.md §7); loaded into Neo4j.

approval rules    <- SOP-MDM-005 Table 4-1 (effective version)
doc requirements  <- SOP-MDM-002 Table 5-1 (vendor creation document matrix)
states            <- SOP-MDM-006 Table 4-1
Each fact keeps its source table id and row so answers can cite the exact cell. Footnotes referenced by a row are
stored in full on the fact. Values are parsed strictly: an unexpected cell aborts the build instead of guessing.
"""
from __future__ import annotations

import re

from app.rag.ingest.model import MARK_RE

LAKH = 100_000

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
VENDOR_TYPES = {
    "DOM_GOODS": "Domestic – Goods",
    "DOM_SERV": "Domestic – Services",
    "MSME": "MSME (Udyam registered)",
    "INDIV": "Individual / Proprietor",
    "IMPORT": "Import / Foreign",
    "ONE_TIME": "One-time vendor",
    "GOVT": "Government / PSU",
}
DOMESTIC = ["DOM_GOODS", "DOM_SERV", "MSME", "INDIV", "GOVT"]
MATRIX_COLS = {"Dom. Goods": "DOM_GOODS", "Dom. Serv.": "DOM_SERV", "MSME": "MSME", "Indiv. / Prop.": "INDIV",
               "Import": "IMPORT", "One-time": "ONE_TIME", "Govt / PSU": "GOVT"}
STEP_ROLES = [("reporting_manager", "Reporting Manager"), ("procurement_head", "Procurement Head"),
              ("finance", "Finance"), ("mdm_steward", "MDM Data Steward")]
REQ = {"M": "mandatory", "C": "conditional", "O": "optional", "—": "not_applicable"}


def strip_marks(text: str) -> str:
    return MARK_RE.sub("", text or "").strip()


def marks(text: str) -> list[str]:
    return MARK_RE.findall(text or "")


def effective_tables(all_rows) -> dict:
    """{(doc_id, table_number): table row dict} over the effective documents of a list of chunker Rows."""
    out = {}
    for r in all_rows:
        if r.document["status"] != "effective":
            continue
        for t in r.tables:
            out[(r.document["doc_id"], t["number"])] = t
    return out


def _table(tables: dict, doc_id: str, number: str):
    t = tables.get((doc_id, number))
    if t is None:
        raise LookupError(f"{doc_id} Table {number} not ingested")
    return t["table_id"], t["header"], t["rows"], t["footnotes"]


def _vendor_types(label: str) -> list[str]:
    lab = strip_marks(label)
    if lab == "All vendor types":
        return list(VENDOR_TYPES)
    if lab == "All domestic vendor types":
        return list(DOMESTIC)
    inv = {v: k for k, v in VENDOR_TYPES.items()}
    if lab not in inv:
        raise ValueError(f"unknown vendor type label {label!r}")
    return [inv[lab]]


def _band(label: str) -> tuple[int | None, int | None]:
    lab = strip_marks(label)
    if lab == "Any":
        return None, None
    m = re.fullmatch(r"([<≥])\s*₹(\d+) lakh", lab)
    if not m:
        raise ValueError(f"unknown spend band {label!r}")
    amt = int(m.group(2)) * LAKH
    return (None, amt) if m.group(1) == "<" else (amt, None)


def approval_rules(tables: dict) -> list[dict]:
    table_id, header, rows, footnotes = _table(tables, "SOP-MDM-005", "4-1")
    out = []
    for i, r in enumerate(rows, start=1):
        ct = CHANGE_TYPES.get(strip_marks(r[0]))
        if ct is None:
            raise ValueError(f"unknown change type {r[0]!r}")
        lo, hi = _band(r[2])
        permitted = not strip_marks(r[3]).startswith("N/A")
        deleg = strip_marks(r[7])
        steps = []
        if permitted:
            non_deleg: set[int] = set()
            if deleg.startswith("No"):
                non_deleg = {1, 2, 3, 4}
            elif m := re.search(r"except step (\d)", deleg):
                non_deleg = {int(m.group(1))}
            for n, ((role, label), cell) in enumerate(zip(STEP_ROLES, r[3:7]), start=1):
                v = strip_marks(cell)
                if v == "—":
                    continue
                if v not in ("Y", "FE", "FC"):
                    raise ValueError(f"row {i}: unexpected step cell {cell!r}")
                level = v if role == "finance" else None
                lbl = {"FE": "Finance Executive – AP Control", "FC": "Finance Controller"}.get(level, label)
                steps.append({"step_no": n, "role": role, "label": lbl, "level": level,
                              "delegable": n not in non_deleg})
        fn = sorted({mk for c in r for mk in marks(c)})
        out.append({
            "rule_id": f"AR-{i:02d}", "change_type": ct, "change_type_label": strip_marks(r[0]),
            "vendor_types": _vendor_types(r[1]), "vendor_type_label": strip_marks(r[1]),
            "min_spend_inr": lo, "max_spend_inr": hi, "spend_band_label": strip_marks(r[2]), "permitted": permitted,
            "steps": steps, "delegation_text": deleg, "notes": strip_marks(r[8]),
            "footnotes": [{"mark": k, "text": footnotes.get(k, "")} for k in fn],
            "source_table_id": table_id, "source_row": i,
        })
    return out


def doc_requirements(tables: dict) -> list[dict]:
    table_id, header, rows, footnotes = _table(tables, "SOP-MDM-002", "5-1")
    cols = []
    for j, h in enumerate(header):
        leaf = h.split(" › ")[-1]
        if leaf in MATRIX_COLS:
            cols.append((j, MATRIX_COLS[leaf]))
    if len(cols) != 7:
        raise ValueError(f"document matrix header not recognised: {header}")
    out = []
    for i, r in enumerate(rows, start=1):
        doc = strip_marks(r[0])
        for j, vt in cols:
            v = strip_marks(r[j])
            if v not in REQ:
                raise ValueError(f"row {i} col {j}: unexpected requirement {r[j]!r}")
            fn = marks(r[j])
            out.append({"req_id": f"DR-{i:02d}-{vt}", "change_type": "CREATE", "vendor_type": vt, "state_code": "*",
                        "document": doc, "requirement": REQ[v], "cell_value": r[j],
                        "footnotes": [{"mark": k, "text": footnotes.get(k, "")} for k in fn],
                        "notes": strip_marks(r[-1]), "source_table_id": table_id, "source_row": i})
    return out


def states(tables: dict) -> list[dict]:
    table_id, header, rows, footnotes = _table(tables, "SOP-MDM-006", "4-1")
    out = []
    for i, r in enumerate(rows, start=1):
        fn = sorted({mk for c in r for mk in marks(c)})
        if not re.fullmatch(r"\d{2}", strip_marks(r[2])):
            raise ValueError(f"row {i}: GST state code {r[2]!r}")
        out.append({"state_code": strip_marks(r[1]), "name": strip_marks(r[0]), "gst_state_code": strip_marks(r[2]),
                    "procurement_cell": strip_marks(r[3]), "address_proof": strip_marks(r[4]),
                    "service_vendors": strip_marks(r[5]), "notes": strip_marks(r[6]),
                    "footnotes": [{"mark": k, "text": footnotes.get(k, "")} for k in fn],
                    "source_table_id": table_id, "source_row": i})
    return out


def extract_all(tables: dict) -> dict:
    return {"approval_rules": approval_rules(tables), "doc_requirements": doc_requirements(tables),
            "states": states(tables)}
