"""Neo4j: the SOP graph (ARCHITECTURE.md §4.2, §7).

Corpus structure
  (:Document {doc_key, doc_id, version, title, status, ...})-[:HAS_SECTION]->(:Section)-[:HAS_SUBSECTION]->(:Section)
  (:Document)-[:SUPERSEDES]->(:Document)                    newer version -> older version of the same doc_id
  (:Section)-[:HAS_TABLE]->(:Table)-[:HAS_ROW]->(:TableRow)-[:CITES_FOOTNOTE]->(:Footnote)<-[:HAS_FOOTNOTE]-(:Table)
  (:Chunk {chunk_id, kind})-[:FROM_SECTION]->(:Section), (:Chunk)-[:FROM_TABLE]->(:Table)
  (:Section)-[:REFERENCES {to_ref, label}]->(:Section|:Table) cross-references, resolved to the effective version
  (:Section {xrefs_json}) the raw cross-references of a section, kept so link_corpus() can be re-run
Knowledge graph (curated from verified tables, every fact -[:SOURCED_FROM]->(:TableRow) for citations)
  (:ApprovalRule)-[:FOR_CHANGE]->(:ChangeType), -[:FOR_VENDOR]->(:VendorType), -[:HAS_STEP]->(:ApprovalStep)-[:PERFORMED_BY]->(:Role)
  (:DocRequirement)-[:FOR_VENDOR]->(:VendorType), -[:FOR_CHANGE]->(:ChangeType), -[:OF_DOCUMENT]->(:DocumentType)
  (:State {state_code, gst_state_code, procurement_cell, address_proof, ...})
Maps are stored as JSON strings (`*_json`) because Neo4j properties cannot hold maps.
"""
from __future__ import annotations

import json
from functools import lru_cache

from neo4j import Driver, GraphDatabase

from app.config import get_settings
from app.kg.extract import marks

CONSTRAINTS = [
    ("Document", "doc_key"), ("Section", "section_id"), ("Table", "table_id"), ("TableRow", "row_id"),
    ("Footnote", "footnote_id"), ("Chunk", "chunk_id"), ("ApprovalRule", "rule_id"), ("ApprovalStep", "step_id"),
    ("ChangeType", "code"), ("VendorType", "code"), ("Role", "code"), ("DocumentType", "name"),
    ("DocRequirement", "req_id"), ("State", "state_code"),
]


@lru_cache
def driver() -> Driver:
    s = get_settings()
    return GraphDatabase.driver(s.neo4j_uri, auth=(s.neo4j_user, s.neo4j_password.get_secret_value()))


def run(cypher: str, **params) -> list[dict]:
    recs, _, _ = driver().execute_query(cypher, params, database_="neo4j")
    return [r.data() for r in recs]


def ensure_schema() -> None:
    for label, key in CONSTRAINTS:
        run(f"CREATE CONSTRAINT {label.lower()}_{key} IF NOT EXISTS FOR (n:{label}) REQUIRE n.{key} IS UNIQUE")
    run("CREATE INDEX document_doc_id IF NOT EXISTS FOR (d:Document) ON (d.doc_id, d.status)")
    run("CREATE INDEX table_number IF NOT EXISTS FOR (t:Table) ON (t.number)")
    run("CREATE INDEX section_number IF NOT EXISTS FOR (s:Section) ON (s.number)")


# ------------------------------------------------------------------------------------------------ corpus
def doc_keys() -> set[str]:
    return {r["k"] for r in run("MATCH (d:Document) RETURN d.doc_key AS k")}


def delete_document(key: str) -> None:
    run("MATCH (n {doc_key:$key}) WHERE n:Document OR n:Section OR n:Table OR n:TableRow OR n:Footnote OR n:Chunk "
        "DETACH DELETE n", key=key)


def load_document(rows) -> None:
    """Replace one document version (chunker Rows) in the graph."""
    d = rows.document
    key = d["doc_key"]
    run("MATCH (n {doc_key:$key}) WHERE n:Document OR n:Section OR n:Table OR n:TableRow OR n:Footnote OR n:Chunk "
        "DETACH DELETE n", key=key)
    doc = {k: (str(v) if v is not None and k == "effective_date" else v) for k, v in d.items()}
    run("CREATE (d:Document) SET d = $doc", doc=doc)
    run("""UNWIND $secs AS s
           CREATE (n:Section {section_id:s.section_id, doc_key:s.doc_key, number:s.number, title:s.title, path:s.path,
                              page_start:s.page_start, page_end:s.page_end, ord:s.ord})
           WITH n, s
           OPTIONAL MATCH (p:Section {section_id:s.parent_id})
           OPTIONAL MATCH (d:Document {doc_key:s.doc_key})
           FOREACH (_ IN CASE WHEN p IS NULL THEN [1] ELSE [] END | MERGE (d)-[:HAS_SECTION]->(n))
           FOREACH (_ IN CASE WHEN p IS NULL THEN [] ELSE [1] END | MERGE (p)-[:HAS_SUBSECTION]->(n))""",
        secs=sorted(rows.sections, key=lambda s: s["ord"]))
    tabs, trows, fns = [], [], []
    for t in rows.tables:
        tabs.append({"table_id": t["table_id"], "doc_key": key, "section_id": t["section_id"], "number": t["number"],
                     "caption": t["caption"], "header": t["header"], "page_start": t["page_start"],
                     "page_end": t["page_end"], "n_rows": len(t["rows"])})
        for mark, text in (t["footnotes"] or {}).items():
            fns.append({"doc_key": key, "footnote_id": f"{t['table_id']}^{mark}", "table_id": t["table_id"], "mark": mark, "text": text})
        for i, r in enumerate(t["rows"], start=1):
            trows.append({"doc_key": key, "row_id": f"{t['table_id']}:{i}", "table_id": t["table_id"], "row_no": i,
                          "cells": [c or "" for c in r],
                          "marks": sorted({m for c in r for m in marks(c)})})
    run("""UNWIND $tabs AS t
           CREATE (n:Table) SET n = t
           WITH n, t MATCH (s:Section {section_id:t.section_id}) MERGE (s)-[:HAS_TABLE]->(n)""", tabs=tabs)
    run("""UNWIND $fns AS f
           MATCH (t:Table {table_id:f.table_id})
           CREATE (t)-[:HAS_FOOTNOTE]->(:Footnote {doc_key:f.doc_key, footnote_id:f.footnote_id, mark:f.mark, text:f.text})""", fns=fns)
    run("""UNWIND $rows AS r
           MATCH (t:Table {table_id:r.table_id})
           CREATE (t)-[:HAS_ROW]->(x:TableRow {doc_key:r.doc_key, row_id:r.row_id, row_no:r.row_no, cells:r.cells})
           WITH x, r UNWIND r.marks AS m
           MATCH (f:Footnote {footnote_id: r.table_id + '^' + m})
           MERGE (x)-[:CITES_FOOTNOTE]->(f)""", rows=trows)
    run("""UNWIND $chunks AS c
           CREATE (n:Chunk {chunk_id:c.chunk_id, doc_key:c.doc_key, kind:c.kind, row_start:c.row_start, row_end:c.row_end})
           WITH n, c
           OPTIONAL MATCH (s:Section {section_id:c.section_id})
           OPTIONAL MATCH (t:Table {table_id:c.table_id})
           FOREACH (_ IN CASE WHEN s IS NULL THEN [] ELSE [1] END | MERGE (n)-[:FROM_SECTION]->(s))
           FOREACH (_ IN CASE WHEN t IS NULL THEN [] ELSE [1] END | MERGE (n)-[:FROM_TABLE]->(t))""",
        chunks=[{k: c[k] for k in ("chunk_id", "doc_key", "kind", "row_start", "row_end", "section_id", "table_id")}
                for c in rows.chunks])
    # unresolved cross-references wait on the section as JSON; link_corpus() turns them into REFERENCES
    pending: dict[str, list] = {}
    for x in rows.xrefs:
        pending.setdefault(x["from_section"], []).append(
            {"to_doc_id": x.get("to_doc_id") or "", "to_ref": x["to_ref"], "label": x.get("label")})
    run("""UNWIND $p AS p MATCH (s:Section {doc_key:$key, section_id:p.sid}) SET s.xrefs_json = p.j""",
        key=key, p=[{"sid": k, "j": json.dumps(v, ensure_ascii=False)} for k, v in pending.items()])


def effective_tables(exclude_doc_ids=()) -> dict:
    """{(doc_id, table number): table} of every effective, verified document version in the graph, in the shape
    kg.extract expects (table_id, header, rows, footnotes). Used to rebuild the rule facts when only some documents
    were (re)loaded: the others' tables come from here instead of having to be parsed again."""
    rows = run("""MATCH (d:Document {status:'effective'}) WHERE coalesce(d.verified, true) AND NOT d.doc_id IN $x
                  MATCH (t:Table {doc_key:d.doc_key})
                  OPTIONAL MATCH (t)-[:HAS_ROW]->(r:TableRow)
                  WITH d, t, r ORDER BY r.row_no
                  WITH d, t, collect(r.cells) AS rows
                  OPTIONAL MATCH (t)-[:HAS_FOOTNOTE]->(f:Footnote)
                  RETURN d.doc_id AS doc_id, t.number AS number, t.table_id AS id, t.header AS header, rows,
                         collect([f.mark, f.text]) AS fns""", x=list(exclude_doc_ids))
    return {(r["doc_id"], r["number"]): {"table_id": r["id"], "header": r["header"], "rows": r["rows"],
                                         "footnotes": {m: t for m, t in r["fns"] if m}} for r in rows}


def documents() -> list[dict]:
    return run("""MATCH (d:Document) OPTIONAL MATCH (c:Chunk {doc_key:d.doc_key})
                  RETURN d.doc_key AS doc_key, d.doc_id AS doc_id, d.version AS version, d.title AS title,
                         d.status AS status, d.audience AS audience, d.file_name AS file_name,
                         d.effective_date AS effective_date, coalesce(d.verified, true) AS verified,
                         d.auto_superseded AS auto_superseded, d.file_sha256 AS file_sha256,
                         count(c) AS chunks
                  ORDER BY d.doc_id, d.version""")


def set_document(doc_key: str, **props) -> None:
    run("MATCH (d:Document {doc_key:$k}) SET d += $p", k=doc_key, p=props)


def link_corpus() -> dict:
    """After all documents are loaded: version chain + cross-references resolved to the effective target."""
    run("MATCH (:Document)-[r:SUPERSEDES]->(:Document) DELETE r")
    run("""MATCH (new:Document {status:'effective'}), (old:Document {status:'superseded'})
           WHERE new.doc_id = old.doc_id MERGE (new)-[:SUPERSEDES]->(old)""")
    run("MATCH (:Section)-[r:REFERENCES]->() DELETE r")
    run("MATCH ()-[r:XREF_PENDING]->() DELETE r")   # temporary self-loops left by older loader versions
    pending = [{"sid": r["sid"], "doc": x["to_doc_id"] or r["key"].split("@")[0], "to_ref": x["to_ref"], "label": x["label"]}
               for r in run("MATCH (s:Section) WHERE s.xrefs_json IS NOT NULL "
                            "RETURN s.section_id AS sid, s.doc_key AS key, s.xrefs_json AS j")
               for x in json.loads(r["j"])]
    sec = run("""UNWIND $pending AS p
                 MATCH (s:Section {section_id:p.sid})
                 OPTIONAL MATCH (d:Document {doc_id:p.doc, status:'effective'})
                 OPTIONAL MATCH (d)-[:HAS_SECTION|HAS_SUBSECTION*1..4]->(ts:Section)
                   WHERE p.to_ref STARTS WITH '§' AND ts.number = trim(substring(p.to_ref, 1))
                 OPTIONAL MATCH (d)-[:HAS_SECTION|HAS_SUBSECTION|HAS_TABLE*1..5]->(tt:Table)
                   WHERE p.to_ref STARTS WITH 'Table ' AND tt.number = split(substring(p.to_ref, 6), ' ')[0]
                 WITH s, p, coalesce(ts, tt) AS target
                 FOREACH (_ IN CASE WHEN target IS NULL THEN [] ELSE [1] END |
                   MERGE (s)-[:REFERENCES {to_ref:p.to_ref, label:p.label}]->(target))
                 RETURN count(p) AS total, count(target) AS resolved""", pending=pending)
    return sec[0] if sec else {"total": 0, "resolved": 0}


# ------------------------------------------------------------------------------------------------ KG
def load_kg(kg: dict) -> dict:
    from app.kg.extract import CHANGE_TYPES, STEP_ROLES, VENDOR_TYPES
    run("MATCH (n) WHERE n:ApprovalRule OR n:ApprovalStep OR n:DocRequirement OR n:State OR n:ChangeType "
        "OR n:VendorType OR n:Role OR n:DocumentType OR n:FieldRequirement DETACH DELETE n")
    run("UNWIND $x AS c CREATE (:ChangeType {code:c.code, label:c.label})",
        x=[{"code": v, "label": k} for k, v in CHANGE_TYPES.items()])
    run("UNWIND $x AS v CREATE (:VendorType {code:v.code, label:v.label})",
        x=[{"code": k, "label": v} for k, v in VENDOR_TYPES.items()])
    run("UNWIND $x AS r CREATE (:Role {code:r.code, label:r.label})",
        x=[{"code": c, "label": l} for c, l in STEP_ROLES])
    rules = [{**{k: v for k, v in r.items() if k not in ("steps", "footnotes", "vendor_types")},
              "vendor_types": r["vendor_types"], "footnotes_json": json.dumps(r["footnotes"], ensure_ascii=False),
              "steps": [{**s, "step_id": f"{r['rule_id']}/{s['step_no']}"} for s in r["steps"]]}
             for r in kg["approval_rules"]]
    run("""UNWIND $rules AS r
           CREATE (a:ApprovalRule {rule_id:r.rule_id, change_type:r.change_type, change_type_label:r.change_type_label,
                   vendor_type_label:r.vendor_type_label, min_spend_inr:r.min_spend_inr, max_spend_inr:r.max_spend_inr,
                   spend_band_label:r.spend_band_label, permitted:r.permitted, delegation_text:r.delegation_text,
                   notes:r.notes, footnotes_json:r.footnotes_json, source_table_id:r.source_table_id,
                   source_row:r.source_row})
           WITH a, r
           MATCH (ct:ChangeType {code:r.change_type}) CREATE (a)-[:FOR_CHANGE]->(ct)
           WITH a, r
           OPTIONAL MATCH (row:TableRow {row_id: r.source_table_id + ':' + toString(r.source_row)})
           FOREACH (_ IN CASE WHEN row IS NULL THEN [] ELSE [1] END | CREATE (a)-[:SOURCED_FROM]->(row))
           WITH a, r
           UNWIND r.vendor_types AS vt MATCH (v:VendorType {code:vt}) CREATE (a)-[:FOR_VENDOR]->(v)""", rules=rules)
    run("""UNWIND $rules AS r UNWIND r.steps AS s
           MATCH (a:ApprovalRule {rule_id:r.rule_id}), (role:Role {code:s.role})
           CREATE (a)-[:HAS_STEP]->(st:ApprovalStep {step_id:s.step_id, step_no:s.step_no, label:s.label,
                   level:s.level, delegable:s.delegable})-[:PERFORMED_BY]->(role)""", rules=rules)
    reqs = [{**{k: v for k, v in r.items() if k != "footnotes"},
             "footnotes_json": json.dumps(r["footnotes"], ensure_ascii=False)} for r in kg["doc_requirements"]]
    run("""UNWIND $reqs AS r
           MERGE (dt:DocumentType {name:r.document})
           CREATE (q:DocRequirement {req_id:r.req_id, requirement:r.requirement, cell_value:r.cell_value,
                   state_code:r.state_code, notes:r.notes, footnotes_json:r.footnotes_json,
                   source_table_id:r.source_table_id, source_row:r.source_row})
           CREATE (q)-[:OF_DOCUMENT]->(dt)
           WITH q, r
           MATCH (ct:ChangeType {code:r.change_type}) CREATE (q)-[:FOR_CHANGE]->(ct)
           WITH q, r
           MATCH (v:VendorType) WHERE r.vendor_type = '*' OR v.code = r.vendor_type
           CREATE (q)-[:FOR_VENDOR]->(v)
           WITH q, r
           OPTIONAL MATCH (row:TableRow {row_id: r.source_table_id + ':' + toString(r.source_row)})
           FOREACH (_ IN CASE WHEN row IS NULL THEN [] ELSE [1] END | CREATE (q)-[:SOURCED_FROM]->(row))""", reqs=reqs)
    frs = [{**{k: v for k, v in r.items() if k != "footnotes"},
            "footnotes_json": json.dumps(r["footnotes"], ensure_ascii=False)} for r in kg.get("field_requirements", [])]
    run("""UNWIND $frs AS r
           CREATE (f:FieldRequirement {req_id:r.req_id, attribute_group:r.attribute_group, field:r.field,
                   sap_field:r.sap_field, format:r.format, account_group:r.account_group, requirement:r.requirement,
                   cell_value:r.cell_value, footnotes_json:r.footnotes_json, source_table_id:r.source_table_id,
                   source_row:r.source_row})
           WITH f, r
           UNWIND r.vendor_types AS vt MATCH (v:VendorType {code:vt}) CREATE (f)-[:FOR_VENDOR]->(v)
           WITH DISTINCT f, r
           OPTIONAL MATCH (row:TableRow {row_id: r.source_table_id + ':' + toString(r.source_row)})
           FOREACH (_ IN CASE WHEN row IS NULL THEN [] ELSE [1] END | CREATE (f)-[:SOURCED_FROM]->(row))""", frs=frs)
    sts = [{**{k: v for k, v in r.items() if k != "footnotes"},
            "footnotes_json": json.dumps(r["footnotes"], ensure_ascii=False)} for r in kg["states"]]
    run("""UNWIND $sts AS s
           CREATE (n:State) SET n = s
           WITH n, s
           OPTIONAL MATCH (row:TableRow {row_id: s.source_table_id + ':' + toString(s.source_row)})
           FOREACH (_ IN CASE WHEN row IS NULL THEN [] ELSE [1] END | CREATE (n)-[:SOURCED_FROM]->(row))""", sts=sts)
    c = run("""MATCH (a:ApprovalRule) WITH count(a) AS rules
               MATCH (q:DocRequirement) WITH rules, count(q) AS reqs
               MATCH (s:State) WITH rules, reqs, count(s) AS states
               OPTIONAL MATCH (f:FieldRequirement) WITH rules, reqs, states, count(f) AS fields
               OPTIONAL MATCH (x)-[:SOURCED_FROM]->(:TableRow)
               RETURN rules, reqs, states, fields, count(x) AS sourced""")[0]
    return {"approval_rules": c["rules"], "doc_requirements": c["reqs"], "field_requirements": c["fields"],
            "states": c["states"], "sourced": c["sourced"]}


def counts() -> dict:
    return {r["label"]: r["n"] for r in run("MATCH (n) UNWIND labels(n) AS label RETURN label, count(*) AS n")}
