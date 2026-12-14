"""Missing-items check: compare a batch with the SOPs (asked for by the MDM team on 2026-12-14: "as per the SOP you
are supposed to upload A, B, C — you uploaded A and B, C is missing").

Documents   creation  -> SOP-MDM-002 Table 5-1 (by vendor type)
            changes   -> SOP-MDM-003 Table 4-2 (by change type)
Fields      creation  -> SOP-MDM-010 Table 4-1 (mandatory by account group; section = attribute group)

Deterministic: rules come from the knowledge graph (Neo4j), the batch from Postgres; no model involved. A conditional
item is evaluated only where the SOP condition can be read from the batch itself (GST registration, MSME indicator,
goods vs services, cheque vs bank letter); any other conditional item that is not attached is listed as "check if it
applies to you", never as missing. Fields maintained by MDM or the Tax team are not the requester's job and are skipped.
Documents the MDM Validator adds during validation (penny-drop report, call-back record) are ignored.
"""
from __future__ import annotations

import logging

from app.kg import query as kgq

log = logging.getLogger(__name__)

OPEN = ("draft", "submitted", "in_approval", "sent_back")
MDM_MAINTAINED = ("by MDM", "Tax team only", "Derived from")
GST_CERT = "GST registration certificate (Form GST REG-06)"
GST_DECL = "GST non-registration declaration (Annexure C)"
CHEQUE = "Cancelled cheque with printed name"
BANK_LETTER = "Bank confirmation letter on bank letterhead"
REGISTERED = ("Registered", "Composition", "SEZ")
DOC_PROBLEM = {"expired": "attached but older than the SOP allows", "deleted_unmasked": "deleted: unmasked Aadhaar"}


def _src(r: dict) -> str:
    tid = r["source_table_id"]
    doc, table = tid.split("#T")[0].split("@")[0], tid.split("#T")[-1]
    return f"{doc} Table {table} row {r['source_row']}"


def _marks(r: dict) -> list[str]:
    return [f["mark"] for f in r.get("footnotes") or []]


def _fn(r: dict) -> str:
    return " ".join(f"[{f['mark']}] {f['text']}" for f in r.get("footnotes") or [])


def check(data: dict) -> dict | None:
    """missing_items UI block for an open batch, or None when the batch is closed or the rules are unavailable."""
    cr = data["cr"]
    if cr["status"] not in OPEN:
        return None
    try:
        return _check(data)
    except Exception as e:                       # KG down: the status card still works without the check
        log.warning("missing-items check unavailable: %s", e)
        return None


def _check(data: dict) -> dict:
    cr, vt, ct = data["cr"], data["cr"]["vendor_type"], data["cr"]["change_type"]
    fields = {f["field"]: f["value"] for f in data.get("fields") or []}
    vendor = data.get("vendor") or {}
    docs = {}
    for d in data["documents"]:
        if d.get("uploaded_by", "requester") == "requester" and d.get("doc_name"):
            docs[d["doc_name"]] = d["status"]
    if ct == "CREATE":
        registered = fields.get("GST category") in REGISTERED if fields.get("GST category") else True
    else:
        registered = bool(vendor.get("gstin"))
    msme = fields.get("MSME indicator") == "Yes"

    missing_docs, problem_docs, to_check = [], [], []
    reqs = kgq.required_documents(vt, ct)
    names = {r["document"] for r in reqs}
    for r in reqs:
        name, req = r["document"], r["requirement"]
        if req in ("not_applicable", "optional"):
            continue
        # conditions the batch itself answers
        if name == GST_CERT and not registered and ("d" in _marks(r) or ct != "CREATE"):
            continue                                            # footnote d: unregistered vendors use Annexure C
        if name == GST_DECL:
            req = "mandatory" if not registered else "skip"
        if name == GST_CERT and req == "conditional" and registered:
            req = "mandatory"
        # bank proof: import vendors need the bank letter; domestic vendors need a cheque OR the bank letter
        if name == BANK_LETTER:
            req = "mandatory" if vt == "IMPORT" else ("skip" if CHEQUE in names else req)
        if name == CHEQUE:
            req = "skip" if vt == "IMPORT" else "either"
        if req == "skip":
            continue
        status = docs.get(name)
        if status == "attached":
            continue
        if status in DOC_PROBLEM:
            problem_docs.append({"doc": name, "problem": DOC_PROBLEM[status], "source": _src(r)})
            continue
        if req == "either":                                     # cheque missing: a bank letter also satisfies it
            if docs.get(BANK_LETTER) == "attached":
                continue
            missing_docs.append({"doc": f"{CHEQUE} (or a bank confirmation letter)", "requirement": "mandatory",
                                 "note": r["notes"], "source": _src(r)})
        elif req == "mandatory":
            missing_docs.append({"doc": name, "requirement": "mandatory", "note": r["notes"], "source": _src(r)})
        else:
            to_check.append({"item": name, "why": _fn(r) or r["notes"], "source": _src(r)})

    missing_fields = []
    if ct == "CREATE" and fields:
        for f in kgq.field_requirements(vt):
            if any(m in f["format"] for m in MDM_MAINTAINED):
                continue
            if fields.get(f["field"]) not in (None, ""):
                continue
            req, mk = f["requirement"], _marks(f)
            if req == "conditional":
                if "b" in mk:
                    req = "mandatory" if registered else "skip"
                elif "e" in mk:
                    req = "mandatory" if msme else "skip"
                elif "f" in mk:
                    req = "mandatory" if vt == "DOM_GOODS" else "skip"
            if req == "mandatory":
                missing_fields.append({"group": f["attribute_group"], "field": f["field"], "source": _src(f),
                                       "conditional": bool(mk)})
            elif req == "conditional":
                to_check.append({"item": f"Field: {f['field']} ({f['attribute_group']})", "why": _fn(f), "source": _src(f)})

    sources = ["SOP-MDM-002 Table 5-1" if ct == "CREATE" else "SOP-MDM-003 Table 4-2"]
    if ct == "CREATE":
        sources.append("SOP-MDM-010 Table 4-1")
    n = len(missing_docs) + len(problem_docs) + len(missing_fields)
    return {"type": "missing_items", "cr_id": cr["cr_id"], "status": cr["status"], "complete": n == 0,
            "change_type": ct, "vendor_type_code": vt,
            "missing_docs": missing_docs, "problem_docs": problem_docs, "missing_fields": missing_fields,
            "to_check": to_check[:8], "attached": sorted(k for k, v in docs.items() if v == "attached"),
            "sources": sources}


def summary(block: dict) -> str:
    """One-line, template-built answer in the MDM team's words."""
    cid = block["cr_id"]
    if block["complete"]:
        s = f"{cid} has every mandatory document and field the SOPs ask for ({', '.join(block['sources'])})."
        if block["to_check"]:
            s += f" {len(block['to_check'])} conditional item{'s' if len(block['to_check']) != 1 else ''} may apply — see the card."
        return s
    parts = []
    if block["missing_docs"]:
        parts.append("as per the SOP you also need to upload " + _join([m["doc"] for m in block["missing_docs"]]))
    if block["problem_docs"]:
        parts.append("re-upload " + _join([f"{p['doc']} ({p['problem']})" for p in block["problem_docs"]]))
    if block["missing_fields"]:
        parts.append("fill in " + _join([f"{m['field']} ({m['group']})" for m in block["missing_fields"]]))
    att = len(block["attached"])
    lead = f"{cid}: you attached {att} document{'s' if att != 1 else ''}, but "
    used = sorted({m["source"].split(" row")[0] for k in ("missing_docs", "problem_docs", "missing_fields") for m in block[k]})
    return lead + "; ".join(parts) + f" ({', '.join(used or block['sources'])})."


def _join(xs: list[str]) -> str:
    return xs[0] if len(xs) == 1 else ", ".join(xs[:-1]) + " and " + xs[-1]
