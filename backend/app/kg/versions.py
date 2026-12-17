"""The approval rules that applied on a date. A batch follows the approval matrix that was in force when it was
submitted (SOP-MDM-005 §4.4: "batches submitted before 15 April 2026 continue to follow the ₹25 lakh threshold"), so
for a dated question the rule is picked here, in code, from that version's Table 4-1, instead of asking the model to
redo the spend band with an earlier threshold (which it got wrong).

Which version: the latest revision (revision_history of the effective SOP) on or before the date. Its table: the stored
document version with the same major version (v3.0 rules = v3.1 rules: 3.1 only clarified wording). When that is the
effective version, today's rules already apply and nothing changes."""
from __future__ import annotations

import logging
from functools import lru_cache

from app.kg import extract
from app.stores.neo4j_store import run

log = logging.getLogger(__name__)
DOC = "SOP-MDM-005"


def version_in_force(as_of: str, doc_id: str = DOC) -> str | None:
    from app.rag.plan import _revisions
    seen = [(day, ver) for day, doc, ver, _ in _revisions() if doc == doc_id and day <= as_of]
    return max(seen)[1] if seen else None


def _major(version: str) -> str:
    return str(version).split(".")[0]


@lru_cache(maxsize=4)
def _stored(doc_id: str = DOC) -> tuple[tuple[str, str, str], ...]:
    """(doc_key, version, status) of every ingested version of the SOP."""
    rows = run("MATCH (d:Document {doc_id:$d}) RETURN d.doc_key AS key, d.version AS v, d.status AS s", d=doc_id)
    return tuple((r["key"], str(r["v"]), r["s"]) for r in rows)


@lru_cache(maxsize=4)
def _rules_of(doc_key: str) -> tuple[dict, ...]:
    """That version's Table 4-1 read back from the graph and parsed like the effective one (kg/extract.py)."""
    t = run("""MATCH (t:Table {doc_key:$k, number:'4-1'}) OPTIONAL MATCH (t)-[:HAS_ROW]->(r)
               WITH t, r ORDER BY r.row_no
               RETURN t.table_id AS id, t.header AS header, collect(r.cells) AS rows""", k=doc_key)
    if not t or not t[0]["rows"]:
        return ()
    fns = run("MATCH (:Table {table_id:$id})-[:HAS_FOOTNOTE]->(f) RETURN f.mark AS mark, f.text AS text", id=t[0]["id"])
    table = {"table_id": t[0]["id"], "header": t[0]["header"], "rows": t[0]["rows"],
             "footnotes": {f["mark"]: f["text"] for f in fns}}
    return tuple(extract.approval_rules({(DOC, "4-1"): table}))


def _in_band(rule: dict, amount: int | None) -> bool:
    lo, hi = rule.get("min_spend_inr"), rule.get("max_spend_inr")
    return amount is None or ((lo is None or amount >= lo) and (hi is None or amount < hi))


def dated_approval_rules(as_of: str, change_type: str, vendor_type: str | None,
                         amount: int | None) -> tuple[str, list[dict]] | None:
    """(version in force, its matching rules) when the batch's date falls under an earlier SOP-MDM-005 version;
    None when today's rules apply or the earlier table is not available."""
    ver = version_in_force(as_of)
    if not ver:
        return None
    try:
        same = [s for s in _stored() if _major(s[1]) == _major(ver)]
        if not same or any(status == "effective" for _, _, status in same):
            return None
        key, stored_ver, _ = max(same, key=lambda s: s[1])
        rules = [dict(r) for r in _rules_of(key)
                 if r["change_type"] == change_type and (vendor_type is None or vendor_type in r["vendor_types"])
                 and _in_band(r, amount)]
    except Exception as e:          # an older table that does not parse: fall back to today's rules + version notes
        log.warning("dated approval rules unavailable for %s: %s", as_of, e)
        return None
    for r in rules:
        r["rule_id"] = f"{r['rule_id']} (v{stored_ver})"
        r["version"] = stored_ver
    return (ver, rules) if rules else None
