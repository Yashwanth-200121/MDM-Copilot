"""Field values for change batches (bank, address, GST, name, MSME, contact, payment terms, extension, block/unblock).

gen_mock_crs.py writes field values only for vendor-creation batches. A change batch carries just the fields it changes,
each with the value in the vendor master today (old_value) and the value the requester asked for (value). Values are
drawn from a random generator seeded per batch ID, so this pass never shifts the main simulation's data and gives the
same result on every run.

Usage:  python tools/gen/gen_change_fields.py      (rewrites data/mock/cr_fields.json in place; creation rows kept)
"""
from __future__ import annotations

import json
import random
import re

from gen_mock_crs import BANKS, CITIES, OUT, STREETS, make_gstin, procurement_cells

CONTACTS = ["Mr. R. Patil", "Ms. S. Iyer", "Mr. A. Khan", "Ms. P. Shah", "Mr. M. Das", "Ms. K. Nair", "Mr. V. Rao", "Ms. N. Gupta"]
SWIFT = ["DEUTDEFFXXX", "COBADEFFXXX", "NDEASESSXXX", "HANDSESSXXX", "BNPAFRPPXXX"]
PURCH_ORGS = ["PO10 – West", "PO20 – South", "PO30 – North", "PO40 – East"]
UDYAM_STATE = {"MH": "MH", "GJ": "GJ", "KA": "KR", "TN": "TN", "DL": "DL", "HR": "HR", "UP": "UP", "WB": "WB", "TS": "TS"}


def _slug(name: str) -> str:
    return "".join(ch for ch in name.lower() if ch.isalnum())[:14] or "vendor"


def _mobile(rng) -> str:
    return f"{rng.choice('6789')}{rng.randint(10 ** 8, 10 ** 9 - 1)}"


def _masked_acct(rng) -> str:
    return f"XXXXXX{rng.randint(0, 9999):04d}"


def _renamed(rng, name: str) -> str:
    base = re.sub(r"\s+(Pvt Ltd|Private Limited|LLP|& Co\.|Enterprises|Ltd)$", "", name).strip()
    return rng.choice([f"{base} Industries Pvt Ltd", f"{base} Technologies Pvt Ltd", f"{base} India Ltd", f"{base} Solutions LLP"])


def fields_for(cr: dict, v: dict, cells: dict) -> list[tuple[str, str, str | None, str | None]]:
    """(group, field, old_value, new_value) for one change batch."""
    rng = random.Random(cr["cr_id"])
    ct, j = cr["change_type"], (cr.get("justification") or "").lower()
    imp = v["vendor_type"] == "IMPORT"
    out: list[tuple[str, str, str | None, str | None]] = []
    if ct == "BANK_CHANGE":
        if imp:
            out += [("Bank", "Bank key (IFSC)", v.get("bank_key"), rng.choice([s for s in SWIFT if s != v.get("bank_key")])),
                    ("Bank", "Bank account number", v.get("bank_account_masked"), _masked_acct(rng)),
                    ("Bank", "Bank proof type", None, "Bank letter")]
        else:
            code, bank = rng.choice([b for b in BANKS if not (v.get("bank_key") or "").startswith(b[0])])
            out += [("Bank", "Bank name", v.get("bank_name"), bank),
                    ("Bank", "Bank key (IFSC)", v.get("bank_key"), f"{code}0{rng.randint(0, 999999):06d}"),
                    ("Bank", "Bank account number", v.get("bank_account_masked"), _masked_acct(rng)),
                    ("Bank", "Bank proof type", None, rng.choice(["Cancelled cheque", "Bank letter"]))]
        out.append(("Bank", "Account holder name", None, v["name"][:35]))
    elif ct == "CONTACT_CHANGE":
        old_p, new_p = rng.sample(CONTACTS, 2)
        slug = _slug(v["name"])
        if "e-mail" in j or "email" in j:
            out.append(("Communication", "E-mail", f"accounts@{slug}.example", f"payables@{slug}.example"))
        else:
            out += [("Communication", "Contact person", f"{old_p} (Accounts)", f"{new_p} (Accounts)"),
                    ("Communication", "Mobile number", _mobile(rng), _mobile(rng))]
    elif ct in ("ADDR_SAME_STATE", "ADDR_STATE_CHANGE"):
        st = v.get("state_code") or "MH"
        new_st = st if ct == "ADDR_SAME_STATE" else rng.choice([s for s in CITIES if s != st and s in cells])
        city, pin = rng.choice(CITIES[new_st])
        out += [("Address", "Street / house number", f"{rng.randint(1, 250)}, {rng.choice(STREETS)}",
                 f"{rng.randint(1, 250)}, {rng.choice(STREETS)}"),
                ("Address", "City", v.get("city"), city), ("Address", "Postal code", v.get("postal_code"), pin)]
        if ct == "ADDR_STATE_CHANGE":
            out.append(("Address", "Region (state)", st, new_st))
            if v.get("pan"):
                out.append(("Tax", "Tax Number 3 (GSTIN)", v.get("gstin"), make_gstin(rng, cells[new_st]["gst_code"], v["pan"])))
    elif ct == "GST_CHANGE":
        st = v.get("state_code") or "MH"
        if "additional place" in j and v.get("gstin"):
            other = rng.choice([s for s in CITIES if s != st and s in cells])
            out.append(("Tax", "Tax Number 3 (GSTIN)", v.get("gstin"),
                        f"{v['gstin']} (existing) + {make_gstin(rng, cells[other]['gst_code'], v['pan'])} ({other})"))
        else:
            out += [("Tax", "GST category", "Unregistered", "Registered"),
                    ("Tax", "Tax Number 3 (GSTIN)", None, make_gstin(rng, cells.get(st, cells["MH"])["gst_code"], v["pan"])
                     if v.get("pan") else None)]
    elif ct == "NAME_CHANGE":
        new = _renamed(rng, v["name"])
        out += [("General", "Name 1 (legal name)", v["name"][:35], new[:35]),
                ("Tax", "PAN holder name", v["name"][:35], new[:35]),
                ("Bank", "Account holder name", v["name"][:35], new[:35])]
    elif ct == "MSME_UPDATE":
        st = UDYAM_STATE.get(v.get("state_code") or "", "MH")
        if "micro to small" in j:
            out.append(("MSME", "MSME category", "Micro", "Small"))
        else:
            out += [("MSME", "MSME indicator", "No", "Yes"), ("MSME", "MSME category", None, rng.choice(["Micro", "Small"])),
                    ("MSME", "Udyam registration number", None, f"UDYAM-{st}-{rng.randint(10, 35):02d}-{rng.randint(0, 9999999):07d}")]
    elif ct == "PAYMENT_TERMS":
        old = v.get("payment_terms_days") or 45
        out.append(("Company code", "Payment terms", f"{old} days", f"{rng.choice([d for d in (30, 45, 60, 90) if d != old])} days"))
    elif ct == "EXTEND":
        plant = re.search(r"to supply to (.+?) as well|for (.+?)\.$", cr.get("justification") or "")
        out += [("Purchasing", "Purchasing organisation", None, rng.choice(PURCH_ORGS)),
                ("Purchasing", "Plant", None, (plant.group(1) or plant.group(2)) if plant else None),
                ("Company code", "Payment terms", None, f"{v.get('payment_terms_days') or 45} days"),
                ("Company code", "Reconciliation account", None, "160000")]
    elif ct == "BLOCK":
        out += [("Control", "Purchasing block", "No", "Yes"), ("Control", "Posting block", "No", "Yes"),
                ("Control", "Block reason", None, cr.get("block_reason"))]
    elif ct == "UNBLOCK":
        out += [("Control", "Purchasing block", "Yes", "No"), ("Control", "Posting block", "Yes", "No"),
                ("Control", "Block reason", v.get("block_reason") or cr.get("block_reason"), None)]
    return out


def main():
    crs = json.loads((OUT / "change_requests.json").read_text(encoding="utf-8"))
    vendors = {v["vendor_code"]: v for v in json.loads((OUT / "vendors.json").read_text(encoding="utf-8")) if v.get("vendor_code")}
    creates = {c["cr_id"] for c in crs if c["change_type"] == "CREATE"}
    fields = [f for f in json.loads((OUT / "cr_fields.json").read_text(encoding="utf-8"))
              if f["cr_id"] in creates]                      # keep the creation rows from gen_mock_crs.py
    cells = procurement_cells()
    added = 0
    for cr in crs:
        if cr["change_type"] == "CREATE" or cr.get("vendor_code") not in vendors:
            continue
        for group, field, old, new in fields_for(cr, vendors[cr["vendor_code"]], cells):
            fields.append({"cr_id": cr["cr_id"], "attribute_group": group, "field": field, "value": new,
                           "old_value": old, "change": True})
            added += 1
    (OUT / "cr_fields.json").write_text(json.dumps(fields, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"{added} changed field values for {sum(1 for c in crs if c['change_type'] != 'CREATE')} change batches -> cr_fields.json")


if __name__ == "__main__":
    main()
