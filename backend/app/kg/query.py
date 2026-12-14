"""Knowledge-graph lookups over Neo4j (ARCHITECTURE.md §5 tools, §7). Deterministic; every fact carries its source
(table id + row) so the answer can cite the exact table row."""
from __future__ import annotations

import json

from app.stores.neo4j_store import run

RULE_RETURN = """
  a.rule_id AS rule_id, a.change_type AS change_type, a.change_type_label AS change_type_label,
  a.vendor_type_label AS vendor_type_label, a.min_spend_inr AS min_spend_inr, a.max_spend_inr AS max_spend_inr,
  a.spend_band_label AS spend_band_label, a.permitted AS permitted, a.delegation_text AS delegation_text,
  a.notes AS notes, a.footnotes_json AS footnotes_json, a.source_table_id AS source_table_id, a.source_row AS source_row,
  [(a)-[:HAS_STEP]->(s)-[:PERFORMED_BY]->(r) | {step_no:s.step_no, role:r.code, label:s.label, level:s.level,
                                                delegable:s.delegable}] AS steps,
  [(a)-[:FOR_VENDOR]->(v) | v.code] AS vendor_types
"""


def _fix(rule: dict) -> dict:
    rule["steps"] = sorted(rule["steps"], key=lambda s: s["step_no"])
    rule["footnotes"] = json.loads(rule.pop("footnotes_json") or "[]")
    return rule


def approval_chain(change_type: str, vendor_type: str | None = None, spend_inr: int | None = None) -> list[dict]:
    """Rules for a change type; narrowed by vendor type and annual spend when given (bands are [min, max))."""
    rows = run(f"""
        MATCH (a:ApprovalRule {{change_type:$ct}})
        WHERE ($vt IS NULL OR EXISTS {{ (a)-[:FOR_VENDOR]->(:VendorType {{code:$vt}}) }})
          AND ($amt IS NULL OR ((a.min_spend_inr IS NULL OR $amt >= a.min_spend_inr)
                                AND (a.max_spend_inr IS NULL OR $amt < a.max_spend_inr)))
        RETURN {RULE_RETURN} ORDER BY a.source_row""", ct=change_type, vt=vendor_type, amt=spend_inr)
    return [_fix(r) for r in rows]


def required_documents(vendor_type: str | None, change_type: str = "CREATE") -> list[dict]:
    """Documents for a change type: creation -> SOP-MDM-002 Table 5-1 (by vendor type); other change types ->
    SOP-MDM-003 Table 4-2 (same for every vendor type, so vendor_type may be None)."""
    rows = run("""
        MATCH (q:DocRequirement)-[:FOR_CHANGE]->(:ChangeType {code:$ct}), (q)-[:OF_DOCUMENT]->(d:DocumentType)
        WHERE $vt IS NULL OR EXISTS { (q)-[:FOR_VENDOR]->(:VendorType {code:$vt}) }
        WITH DISTINCT q, d
        RETURN d.name AS document, q.requirement AS requirement, q.cell_value AS cell_value, q.notes AS notes,
               q.footnotes_json AS footnotes_json, q.source_table_id AS source_table_id, q.source_row AS source_row
        ORDER BY q.source_row""", vt=vendor_type, ct=change_type)
    for r in rows:
        r["footnotes"] = json.loads(r.pop("footnotes_json") or "[]")
    return rows


def field_requirements(vendor_type: str) -> list[dict]:
    """SOP-MDM-010 Table 4-1 fields for the vendor type's account group (requirement not_applicable excluded)."""
    rows = run("""
        MATCH (f:FieldRequirement)-[:FOR_VENDOR]->(:VendorType {code:$vt})
        WHERE f.requirement <> 'not_applicable'
        RETURN f.attribute_group AS attribute_group, f.field AS field, f.format AS format, f.account_group AS account_group,
               f.requirement AS requirement, f.cell_value AS cell_value, f.footnotes_json AS footnotes_json,
               f.source_table_id AS source_table_id, f.source_row AS source_row
        ORDER BY f.source_row""", vt=vendor_type)
    for r in rows:
        r["footnotes"] = json.loads(r.pop("footnotes_json") or "[]")
    return rows


def state_info(state_code: str) -> dict | None:
    rows = run("MATCH (s:State {state_code:$c}) RETURN properties(s) AS s", c=state_code)
    if not rows:
        return None
    s = rows[0]["s"]
    s["footnotes"] = json.loads(s.pop("footnotes_json", None) or "[]")
    return s


def vendor_types() -> dict[str, str]:
    return {r["code"]: r["label"] for r in run("MATCH (v:VendorType) RETURN v.code AS code, v.label AS label")}


def table_row_chunks(table_id: str, row_no: int) -> list[str]:
    """Chunk ids that contain a given table row (for citing a KG fact as a source passage)."""
    return [r["id"] for r in run("""
        MATCH (c:Chunk)-[:FROM_TABLE]->(:Table {table_id:$t})
        WHERE c.row_start <= $r AND c.row_end >= $r
        RETURN c.chunk_id AS id ORDER BY c.kind DESC""", t=table_id, r=row_no)]


def xref_chunks(chunk_ids: list[str], limit: int = 4) -> list[dict]:
    """One cross-reference hop: sections/tables referenced from the sections of the given chunks -> their chunks
    (effective documents only; table targets return the row-group chunks)."""
    return run("""
        MATCH (c:Chunk)-[:FROM_SECTION]->(s:Section)-[x:REFERENCES]->(target)
        WHERE c.chunk_id IN $ids
        WITH DISTINCT target, x.to_ref AS via
        MATCH (tc:Chunk)-[:FROM_SECTION|FROM_TABLE]->(target)
        WHERE tc.kind IN ['prose','table_rows'] AND NOT tc.chunk_id IN $ids
        WITH target, via, tc ORDER BY coalesce(tc.row_start, 0)
        WITH target, via, collect(tc.chunk_id)[0] AS chunk_id
        RETURN chunk_id, via LIMIT $limit""", ids=chunk_ids, limit=limit)
