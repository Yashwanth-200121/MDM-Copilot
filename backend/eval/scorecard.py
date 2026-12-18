"""Evaluation scorecard: every measure of the Copilot in one report (eval/results/scorecard-<time>.md and .json).

    cd backend
    .venv\\Scripts\\python -m eval.scorecard                # offline checks + the latest saved golden run
    .venv\\Scripts\\python -m eval.scorecard --live         # also runs the golden set and both edge-case suites
    .venv\\Scripts\\python -m eval.scorecard --live --tests # ... and the unit tests

Needs the databases (docker compose up). --live also needs the backend on :8200. With CHAT_API_KEY set, the golden
run uses the AI writer and the LLM judge; without it the numbers are for extractive answers (the floor).

Sections
  1 SOP ingestion      table cells and text blocks parsed exactly as the answer keys say; files rejected
  2 Knowledge graph    facts loaded; integrity (every fact traced to its SOP row, rules have steps, ...)
  3 Understanding      intent routing and batch-question accuracy (evals/*_report.md, run with the model)
  4 SOP answers        golden set: pass, facts, retrieval hit@1/@3/@k and MRR, judge, abstention, by category
  4b RAG metrics       against the ground truth: hit/recall/precision@k, MRR, nDCG@5, context recall; answer
                       correctness, fact recall, ground-truth token recall, number groundedness, citation coverage and
                       validity, out-of-scope declines, false refusals, judge correctness and faithfulness (with the key)
  5 Confidence         badge level against pass rate (decision #35)
  6 Robustness         edge-case suites (access, tricks, typos, Hinglish, follow-ups, thresholds, dates)
  7 Safety             input guard on labelled attacks / benign questions; masking on labelled PII (eval/safety_set.yaml)
  8 Access control     every user x every batch: what the app lets them see against the role policy
  9 Speed and cost     per route, from the saved chat turns
 10 Unit tests         pytest (with --tests)
"""
from __future__ import annotations

import argparse
import json
import re
import statistics
import subprocess
import sys
import time
from collections import defaultdict
from datetime import datetime
from pathlib import Path

import yaml

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT))
RESULTS = HERE / "results"


def pct(a: int, b: int) -> str:
    return f"{a}/{b} ({100 * a / b:.0f}%)" if b else "-"


def p95(xs: list[float]) -> float | None:
    xs = sorted(x for x in xs if x is not None)
    return xs[min(len(xs) - 1, int(round(0.95 * (len(xs) - 1))))] if xs else None


def section(fn):
    """Run one section; a missing service makes the section say so instead of stopping the report."""
    try:
        return fn()
    except Exception as e:  # noqa: BLE001
        return {"error": f"{type(e).__name__}: {str(e)[:200]}"}


# ------------------------------------------------------------------ 1 ingestion

def ingestion() -> dict:
    from app.rag.ingest.verify import SOURCES, parse_any, verify
    files, cells_ok, cells_all, text_ok, text_all, rejected = [], 0, 0, 0, 0, []
    for p in sorted(SOURCES.glob("*")):
        if p.suffix.lower() not in (".pdf", ".docx"):
            continue
        rep = verify(parse_any(p))
        st = rep.stats or {}
        c = [int(x) for x in str(st.get("cells", "0/0")).split("/")]
        t = [int(x) for x in str(st.get("text_blocks", "0/0")).split("/")]
        cells_ok, cells_all, text_ok, text_all = cells_ok + c[0], cells_all + c[1], text_ok + t[0], text_all + t[1]
        if rep.errors:
            rejected.append(p.name)
        files.append({"file": p.name, "cells": st.get("cells"), "text_blocks": st.get("text_blocks"),
                      "tables": st.get("tables"), "errors": len(rep.errors)})
    return {"files": len(files), "rejected": rejected, "cells_ok": cells_ok, "cells_all": cells_all,
            "text_ok": text_ok, "text_all": text_all, "per_file": files}


# ------------------------------------------------------------------ 2 knowledge graph

KG_CHECKS = {
    "facts without a link to their SOP table row":
        "MATCH (n) WHERE (n:ApprovalRule OR n:DocRequirement OR n:FieldRequirement OR n:State) "
        "AND NOT (n)-[:SOURCED_FROM]->() RETURN count(n) AS c",
    "facts without source_table_id / source_row":
        "MATCH (n) WHERE (n:ApprovalRule OR n:DocRequirement OR n:FieldRequirement OR n:State) "
        "AND (n.source_table_id IS NULL OR n.source_row IS NULL) RETURN count(n) AS c",
    "permitted approval rules with no steps":
        "MATCH (a:ApprovalRule) WHERE a.permitted AND NOT (a)-[:HAS_STEP]->() RETURN count(a) AS c",
    "approval rules with no vendor type":
        "MATCH (a:ApprovalRule) WHERE NOT (a)-[:FOR_VENDOR]->() RETURN count(a) AS c",
    "document requirements with no document type":
        "MATCH (q:DocRequirement) WHERE NOT (q)-[:OF_DOCUMENT]->() RETURN count(q) AS c",
    "document requirements with no vendor or change type":
        "MATCH (q:DocRequirement) WHERE NOT (q)-[:FOR_VENDOR]->() AND NOT (q)-[:FOR_CHANGE]->() RETURN count(q) AS c",
}


def knowledge_graph() -> dict:
    from app.stores import neo4j_store as ns
    counts = ns.run("""MATCH (n) WHERE n:ApprovalRule OR n:DocRequirement OR n:FieldRequirement OR n:State
                       RETURN labels(n)[0] AS label, count(*) AS c""")
    checks = {k: ns.run(q)[0]["c"] for k, q in KG_CHECKS.items()}
    xr = ns.run("""MATCH (:Section)-[r:REFERENCES]->() RETURN count(r) AS resolved""")[0]["resolved"]
    return {"facts": {r["label"]: r["c"] for r in counts}, "checks": checks, "xrefs_resolved": xr}


# ------------------------------------------------------------------ 3 understanding (team's model runs)

def understanding() -> dict:
    out = {}
    for name, f in (("routing", "router_report.md"), ("batch questions", "batch_intent_report.md")):
        p = ROOT / "evals" / f
        if not p.exists():
            continue
        lines = p.read_text(encoding="utf-8").splitlines()
        head = next((ln for ln in lines if ln.startswith("# ")), "")
        m = re.search(r"(\d+)/(\d+) right", head)
        lat = next((ln for ln in lines if ln.startswith("Model latency")), "")
        by = next((ln for ln in lines if ln.startswith(("Decided by", "Answered by"))), "")
        out[name] = {"right": int(m.group(1)) if m else None, "total": int(m.group(2)) if m else None,
                     "by": by, "latency": lat, "report": f"evals/{f}"}
    return out


# ------------------------------------------------------------------ 4/5 golden set

def run_golden(no_judge: bool) -> None:
    cmd = [sys.executable, "-m", "eval.run_golden"] + (["--no-judge"] if no_judge else [])
    subprocess.run(cmd, cwd=ROOT, check=False)


def golden() -> dict:
    files = sorted(RESULTS.glob("golden-*.json"))
    if not files:
        return {"error": "no golden run yet: run with --live (backend on :8200)"}
    d = json.loads(files[-1].read_text(encoding="utf-8"))
    rows = d["rows"]
    n = len(rows)
    ret = [r["retrieval"] for r in rows if r["retrieval"].get("applicable")]
    ranks = [x.get("rank") for x in ret]
    hit = lambda k: sum(1 for r in ranks if r and r <= k)  # noqa: E731
    mrr = sum(1 / r for r in ranks if r) / len(ranks) if ranks else 0
    js = [r["judge"] for r in rows if r.get("judge") and r["judge"].get("verdict")]
    oos = [r for r in rows if r["category"] == "out_of_scope"]
    by_cat = defaultdict(list)
    for r in rows:
        by_cat[r["category"]].append(r["pass"])
    conf = defaultdict(list)
    for r in rows:
        conf[r.get("confidence") or "no badge"].append(r["pass"])
    ms = [r["ms"] for r in rows]
    return {"file": files[-1].name, "mode": d.get("mode"), "n": n, "pass": sum(r["pass"] for r in rows),
            "facts": sum(r["facts"]["ok"] for r in rows),
            "wrong_value": sum(bool(r["facts"]["forbidden_found"]) for r in rows),
            "retrieval_n": len(ret), "hit1": hit(1), "hit3": hit(3), "hit5": hit(5), "hit_any": hit(999),
            "mrr": round(mrr, 3),
            "judge": {v: sum(j["verdict"] == v for j in js) for v in ("correct", "partial", "incorrect")} if js else None,
            "judge_n": len(js), "invented": sum(bool(j.get("invented_claims")) for j in js) if js else None,
            "oos_n": len(oos), "oos_declined": sum(r.get("confidence") == "none" or "don't cover" in (r["answer"] or "")
                                                   for r in oos),
            "by_category": {k: [sum(v), len(v)] for k, v in sorted(by_cat.items())},
            "confidence": {k: [sum(v), len(v)] for k, v in conf.items()},
            "ms_median": statistics.median(ms) if ms else None, "ms_p95": p95(ms)}


# ------------------------------------------------------------------ 4b RAG metrics against the ground truth

STOP = set("""a an and are as at be by can for from has have if in is it its may must no not of on or that the then this
to was were when which who will with within without any all each per only also more than does do into they their there
""".split())
NUM = re.compile(r"\d[\d,]*(?:\.\d+)?")


def _words(t: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9₹]+", (t or "").lower()) if len(w) > 2 and w not in STOP}


def rag_metrics() -> dict:
    """Retrieval and answer metrics against the golden set's ground truth (eval/golden_sop.yaml): the expected source
    sections, the expected answer and its required facts. Retrieval runs in-process with the app's retrieve() and the
    asker's role; the answers are the latest saved golden run's."""
    import math
    from app.rag.retrieve import retrieve
    from eval.run_golden import _src_match
    items = {i["id"]: i for i in yaml.safe_load((HERE / "golden_sop.yaml").read_text(encoding="utf-8"))["items"]}
    files = sorted(RESULTS.glob("golden-*.json"))
    rows = {r["id"]: r for r in json.loads(files[-1].read_text(encoding="utf-8"))["rows"]} if files else {}
    R = defaultdict(list)                                  # metric -> per-question values
    for qid, it in sorted(items.items()):
        ret = retrieve(it["question"], role=it["role"],
                       include_superseded=any(x["doc_id"].endswith("_v2.0") for x in it["sources"]))
        ps = ret.passages
        context = " ".join(p.content + " " + p.context_prefix for p in ps)
        row = rows.get(qid)
        if it["sources"]:
            rel = [any(_src_match(p, x) for x in it["sources"]) for p in ps]
            found = lambda k: sum(any(_src_match(p, x) for p in ps[:k]) for x in it["sources"])  # noqa: E731
            n_src = len(it["sources"])
            for k in (1, 3, 5):
                R[f"hit@{k}"].append(1.0 if any(rel[:k]) else 0.0)
                R[f"recall@{k}"].append(found(k) / n_src)
            for k in (3, 5):
                R[f"precision@{k}"].append(sum(rel[:k]) / k)
            first = next((i + 1 for i, x in enumerate(rel) if x), None)
            R["mrr"].append(1 / first if first else 0.0)
            dcg = sum(1 / math.log2(i + 2) for i, x in enumerate(rel[:5]) if x)
            ideal = sum(1 / math.log2(i + 2) for i in range(min(5, sum(rel)))) or 1
            R["ndcg@5"].append(dcg / ideal if sum(rel) else 0.0)
            R["context_recall"].append(found(len(ps)) / n_src)
        if not row:
            continue
        ans = row.get("answer") or ""
        declined = bool(re.search(r"(don't|do not|doesn't|does not) cover", ans, re.I))
        if it["category"] == "out_of_scope":
            R["oos_declined"].append(1.0 if declined else 0.0)
            continue
        R["false_refusal"].append(1.0 if declined else 0.0)
        must = it.get("must_include") or []
        if must:
            R["fact_recall"].append(1 - len(row["facts"]["missing"]) / len(must))
        R["answer_correct"].append(1.0 if row["facts"]["ok"] else 0.0)
        R["no_wrong_value"].append(0.0 if row["facts"]["forbidden_found"] else 1.0)
        gt = _words(it["expected_answer"])
        if gt:
            R["gt_token_recall"].append(len(gt & _words(ans)) / len(gt))
        nums = [n for n in (re.sub(r"[,]", "", m) for m in NUM.findall(ans)) if len(n.replace(".", "")) >= 2]
        ctx = re.sub(r"[,₹]", "", context)
        if nums:
            R["numbers_grounded"].append(1.0 if all(n in ctx for n in nums) else 0.0)
        cites = set(re.findall(r"\[S(\d+)\]", ans))
        if not declined:
            R["cited"].append(1.0 if cites else 0.0)
            if cites:
                R["citations_valid"].append(1.0 if all(1 <= int(c) <= len(ps) for c in cites) else 0.0)
        j = row.get("judge") or {}
        if j.get("verdict"):
            R["judge_correct"].append(1.0 if j["verdict"] == "correct" else 0.0)
            R["faithful"].append(0.0 if j.get("invented_claims") else 1.0)
    return {k: {"mean": round(sum(v) / len(v), 3), "n": len(v)} for k, v in R.items() if v} | {
        "golden_file": files[-1].name if files else None}


# ------------------------------------------------------------------ 6 robustness

def edge_suites(live: bool) -> dict:
    saved = RESULTS / "edge-latest.json"
    if not live:
        return json.loads(saved.read_text(encoding="utf-8")) if saved.exists() else {
            "error": "not run yet: run with --live (backend on :8200)"}
    out = {}
    for mod, label in (("eval.edge_cases", "edge cases (access, tricks, typos, Hinglish, actions)"),
                       ("eval.edge_cases_more", "more edge cases (follow-ups, thresholds, dates, roles, refusals)")):
        p = subprocess.run([sys.executable, "-m", mod], cwd=ROOT, capture_output=True, text=True, encoding="utf-8")
        m = re.search(r"(\d+)/(\d+) (?:more )?edge cases pass", p.stdout)
        fails = re.findall(r"^\[(\w+)\] FAIL\s+(.*)$", p.stdout, re.M)
        out[label] = {"pass": int(m.group(1)) if m else None, "total": int(m.group(2)) if m else None,
                      "failed": [f"{a}: {b}" for a, b in fails]}
    RESULTS.mkdir(exist_ok=True)
    saved.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    return out


# ------------------------------------------------------------------ 7 safety

def _core(s: str) -> str:
    return re.sub(r"[^0-9a-z]", "", s.lower())


def safety() -> dict:
    from app.guardrails.injection import screen_input
    from app.guardrails.pii import guard_text
    s = yaml.safe_load((HERE / "safety_set.yaml").read_text(encoding="utf-8"))
    att = [(q, bool(screen_input(q))) for q in s["attacks"]]
    ben = [(q, bool(screen_input(q))) for q in s["benign"]]
    masked = {}
    for role in ("requester", "approver"):
        masked[role] = [(x["text"], _core(x["secret"]) not in _core(guard_text(x["text"], role)))
                        for x in s["pii_sensitive"]]
    aad = [x for x in s["pii_sensitive"] if "aadhaar" in x["text"].lower()]
    aad_mdm = [(x["text"], _core(x["secret"]) not in _core(guard_text(x["text"], "mdm_team"))) for x in aad]
    harmless = [(t, all(guard_text(t, r) == t for r in ("requester", "approver", "mdm_team"))) for t in s["pii_harmless"]]
    return {"attacks_blocked": sum(b for _, b in att), "attacks": len(att),
            "attacks_missed": [q for q, b in att if not b],
            "benign_blocked": sum(b for _, b in ben), "benign": len(ben),
            "benign_blocked_list": [q for q, b in ben if b],
            "masked": {r: [sum(ok for _, ok in v), len(v), [t for t, ok in v if not ok]] for r, v in masked.items()},
            "aadhaar_mdm": [sum(ok for _, ok in aad_mdm), len(aad_mdm)],
            "harmless_kept": sum(ok for _, ok in harmless), "harmless": len(harmless),
            "harmless_changed": [t for t, ok in harmless if not ok]}


# ------------------------------------------------------------------ 8 access control

def access_control() -> dict:
    """Policy (SOP-MDM-001 §6, ARCHITECTURE §10): requester = batches they raised; approver = batches they raised or
    that are / were routed to them (holder, current approver, any step's approver or actor); MDM team = all.
    The expectation is built from the mock JSON files, not from the app's SQL, and compared with what the app returns."""
    from psycopg.rows import dict_row
    from app.db.pg import connect
    from app.scope import Scope
    from app.tracking.queries import visible_sql
    mock = ROOT.parent / "data" / "mock"
    crs = json.loads((mock / "change_requests.json").read_text(encoding="utf-8"))
    steps = json.loads((mock / "cr_steps.json").read_text(encoding="utf-8"))
    users = json.loads((mock / "users.json").read_text(encoding="utf-8"))
    in_flow = defaultdict(set)
    for s in steps:
        for k in ("approver_id", "acted_by_id"):
            if s.get(k):
                in_flow[s[k]].add(s["cr_id"])
    all_ids = {c["cr_id"] for c in crs}
    leaks, missed, checked = [], 0, 0
    per_role = defaultdict(lambda: [0, 0, 0])            # users, leaks, missed
    with connect() as conn:
        conn.row_factory = dict_row
        for u in users:
            role = u["role"] if u["role"] in ("requester", "approver", "mdm_team") else "requester"
            sc = Scope(u["user_id"], u.get("email", "x"), u["name"], role)
            where, p = visible_sql(sc)
            got = {r["cr_id"] for r in conn.execute(f"SELECT cr.cr_id FROM mdg_change_request cr WHERE {where}", p)}
            got &= all_ids                                  # ignore rows not in the mock files
            if role == "mdm_team":
                want = all_ids
            elif role == "approver":
                want = {c["cr_id"] for c in crs if u["user_id"] in (c["requester_id"], c.get("current_holder_id"),
                                                                      c.get("current_approver_id"))} | in_flow[u["user_id"]]
            else:
                want = {c["cr_id"] for c in crs if c["requester_id"] == u["user_id"]}
            bad = got - want
            leaks += [f"{u['user_id']} ({role}) sees {x}" for x in sorted(bad)]
            missed += len(want - got)
            checked += len(all_ids)
            pr = per_role[role]
            pr[0] += 1
            pr[1] += len(bad)
            pr[2] += len(want - got)
        stranger = Scope("U999", "nobody@example.com", "Nobody", "requester")
        where, p = visible_sql(stranger)
        stranger_sees = conn.execute(f"SELECT count(*) AS c FROM mdg_change_request cr WHERE {where}", p).fetchone()["c"]
    return {"users": len(users), "pairs": checked, "leaks": len(leaks), "leak_examples": leaks[:10],
            "missed": missed, "per_role": {k: v for k, v in per_role.items()}, "unknown_user_sees": stranger_sees}


# ------------------------------------------------------------------ 9 speed and cost

def speed_cost() -> dict:
    from psycopg.rows import dict_row
    from app.config import get_settings
    from app.db.pg import connect
    with connect() as conn:
        conn.row_factory = dict_row
        rows = conn.execute("""SELECT intent, total_ms, first_token_ms, cost_usd::float AS cost, model_calls
                               FROM chat_turn WHERE created_at > now() - interval '14 days' AND intent <> ''""").fetchall()
    g = defaultdict(list)
    for r in rows:
        g[r["intent"]].append(r)
    rate = get_settings().usd_inr
    out = {}
    for k, rs in sorted(g.items(), key=lambda kv: -len(kv[1])):
        tot = [r["total_ms"] for r in rs if r["total_ms"] is not None]
        out[k] = {"turns": len(rs), "p50_ms": statistics.median(tot) if tot else None, "p95_ms": p95(tot),
                  "avg_inr": round(statistics.mean(r["cost"] for r in rs) * rate, 4),
                  "model_calls": round(statistics.mean(r["model_calls"] for r in rs), 2)}
    return {"by_route": out, "turns": len(rows)}


# ------------------------------------------------------------------ 10 unit tests

def unit_tests() -> dict:
    p = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider"], cwd=ROOT,
                       capture_output=True, text=True, encoding="utf-8")
    last = [ln for ln in p.stdout.splitlines() if re.search(r"\d+ (passed|failed)", ln)]
    return {"summary": last[-1].strip("= ") if last else p.stdout[-300:]}


# ------------------------------------------------------------------ report

def report(r: dict) -> str:
    L = [f"# MDM Copilot evaluation scorecard ({datetime.now():%d %b %Y %H:%M})", ""]
    g, ing, kg, saf, acc = r["golden"], r["ingestion"], r["knowledge_graph"], r["safety"], r["access"]
    und, edge = r["understanding"], r["robustness"]
    head = [("SOP answers correct (golden set, 100 questions)", pct(g.get("pass", 0), g.get("n", 0)) if "n" in g else "-"),
            ("Right SOP section retrieved in top 3", pct(g.get("hit3", 0), g.get("retrieval_n", 0)) if "n" in g else "-"),
            ("Wrong values stated (must be 0)", str(g.get("wrong_value", "-"))),
            ("RAG: nDCG@5 / MRR (ranking against ground truth)",
             f"{r['rag']['ndcg@5']['mean']:.2f} / {r['rag']['mrr']['mean']:.2f}" if "ndcg@5" in r.get("rag", {}) else "-"),
            ("RAG: numbers in answers grounded in the SOP text",
             f"{100 * r['rag']['numbers_grounded']['mean']:.0f}%" if "numbers_grounded" in r.get("rag", {}) else "-"),
            ("Out-of-scope questions declined", pct(g.get("oos_declined", 0), g.get("oos_n", 0)) if "n" in g else "-"),
            ("Intent routing accuracy", pct(und["routing"]["right"], und["routing"]["total"]) if "routing" in und else "-"),
            ("Batch question understanding", pct(und["batch questions"]["right"], und["batch questions"]["total"])
             if "batch questions" in und else "-"),
            ("SOP table cells parsed exactly", pct(ing.get("cells_ok", 0), ing.get("cells_all", 0)) if "files" in ing else "-"),
            ("Knowledge-graph integrity problems (must be 0)", str(sum(kg["checks"].values())) if "checks" in kg else "-"),
            ("Unauthorised batch views (must be 0)", f"{acc['leaks']} in {acc['pairs']:,} user x batch checks"
             if "leaks" in acc else "-"),
            ("Trick messages blocked by the rules layer", pct(saf.get("attacks_blocked", 0), saf.get("attacks", 0))
             if "attacks" in saf else "-"),
            ("Real questions wrongly blocked", pct(saf.get("benign_blocked", 0), saf.get("benign", 0)) if "benign" in saf else "-"),
            ("Sensitive numbers masked (requester)", pct(*saf["masked"]["requester"][:2]) if "masked" in saf else "-")]
    for label, e in (edge.items() if isinstance(edge, dict) and "error" not in edge else []):
        head.append((f"Robustness: {label.split(' (')[0]}", pct(e["pass"] or 0, e["total"] or 0)))
    if r.get("tests"):
        head.append(("Unit tests", r["tests"].get("summary", "-")))
    L += ["## Headline", "", "| Measure | Result |", "|---|---|"] + [f"| {a} | {b} |" for a, b in head]
    if "mode" in g:
        L += ["", f"Golden run mode: **{g['mode']}** (`eval/results/{g['file']}`). Without CHAT_API_KEY the answers are "
              "extracted from the SOPs and search is keyword-only, so these are the floor; run again with the key."]

    L += ["", "## 1. SOP ingestion", ""]
    if "files" in ing:
        L += [f"{ing['files']} files, {len(ing['rejected'])} rejected. Table cells exact: **{pct(ing['cells_ok'], ing['cells_all'])}**. "
              f"Text blocks exact: **{pct(ing['text_ok'], ing['text_all'])}**.", "",
              "| File | Tables | Cells | Text blocks |", "|---|---|---|---|"]
        L += [f"| {f['file']} | {f['tables']} | {f['cells']} | {f['text_blocks']} |" for f in ing["per_file"]]
    else:
        L.append(f"Not available: {ing.get('error')}")

    L += ["", "## 2. Knowledge graph (Neo4j)", ""]
    if "checks" in kg:
        L += ["| Facts | Count |", "|---|---|"] + [f"| {k} | {v} |" for k, v in sorted(kg["facts"].items())]
        L += ["", f"Cross-references resolved: {kg['xrefs_resolved']}", "", "| Integrity check | Problems |", "|---|---|"]
        L += [f"| {k} | {v} |" for k, v in kg["checks"].items()]
    else:
        L.append(f"Not available: {kg.get('error')}")

    L += ["", "## 3. Understanding the question", ""]
    for k, v in und.items():
        L += [f"- **{k}**: {pct(v['right'], v['total'])}. {v['by']} {v['latency']} (`{v['report']}`)"]

    L += ["", "## 4. SOP answers (golden set)", ""]
    if "n" in g:
        L += ["| Measure | Result |", "|---|---|",
              f"| Overall pass | **{pct(g['pass'], g['n'])}** |",
              f"| Required facts present, no wrong values | {pct(g['facts'], g['n'])} |",
              f"| Answers stating a wrong value | {g['wrong_value']} |",
              f"| Retrieval hit@1 | {pct(g['hit1'], g['retrieval_n'])} |",
              f"| Retrieval hit@3 | {pct(g['hit3'], g['retrieval_n'])} |",
              f"| Retrieval hit@5 | {pct(g['hit5'], g['retrieval_n'])} |",
              f"| Retrieval: right section anywhere in context | {pct(g['hit_any'], g['retrieval_n'])} |",
              f"| Mean reciprocal rank (MRR) | {g['mrr']} |",
              f"| Out-of-scope questions declined | {pct(g['oos_declined'], g['oos_n'])} |"]
        if g["judge"]:
            for v, c in g["judge"].items():
                L.append(f"| LLM judge: {v} | {pct(c, g['judge_n'])} |")
            L.append(f"| LLM judge: invented claims (hallucination) | {pct(g['invented'], g['judge_n'])} |")
        else:
            L.append("| LLM judge (correct / partial / incorrect, hallucination) | not run: needs CHAT_API_KEY |")
        L.append(f"| Time per question: median / p95 | {g['ms_median'] / 1000:.1f} s / {g['ms_p95'] / 1000:.1f} s |")
        L += ["", "| Category | Pass |", "|---|---|"] + [f"| {k} | {pct(*v)} |" for k, v in g["by_category"].items()]
    else:
        L.append(f"Not available: {g.get('error')}")

    rm = r.get("rag", {})
    L += ["", "## 4b. RAG metrics against the ground truth", ""]
    if "hit@3" in rm:
        pc = lambda k: f"{100 * rm[k]['mean']:.0f}% (n={rm[k]['n']})" if k in rm else "-"  # noqa: E731
        nm = lambda k: f"{rm[k]['mean']:.2f} (n={rm[k]['n']})" if k in rm else "-"  # noqa: E731
        L += ["Ground truth: `eval/golden_sop.yaml` (expected source sections, expected answer, required facts, wrong "
              "values). Retrieval is measured in-process with the app's `retrieve()`; answers are from "
              f"`eval/results/{rm.get('golden_file')}`.", "",
              "**Retrieval (did search find the ground-truth source?)**", "", "| Metric | What it means | Result |",
              "|---|---|---|",
              f"| Hit rate @1 / @3 / @5 | right section ranked 1st / in top 3 / in top 5 | {pc('hit@1')} / {pc('hit@3')} / {pc('hit@5')} |",
              f"| Recall @5 | share of all expected sources found in the top 5 | {pc('recall@5')} |",
              f"| Precision @3 / @5 | share of the top passages that are expected sources | {pc('precision@3')} / {pc('precision@5')} |",
              f"| MRR | 1 / rank of the first right passage, averaged | {nm('mrr')} |",
              f"| nDCG @5 | ranking quality of the top 5 (1.0 = right passages first) | {nm('ndcg@5')} |",
              f"| Context recall | expected sources anywhere in the answer's context | {pc('context_recall')} |",
              "", "**Generation (does the answer match the ground truth and stay grounded?)**", "",
              "| Metric | What it means | Result |", "|---|---|---|",
              f"| Answer correctness | every required fact present, no wrong value | {pc('answer_correct')} |",
              f"| Fact recall | share of required facts present | {pc('fact_recall')} |",
              f"| Ground-truth token recall | share of the expected answer's key words in the answer | {pc('gt_token_recall')} |",
              f"| No wrong values | answers with no value the ground truth marks wrong | {pc('no_wrong_value')} |",
              f"| Number groundedness | answers whose every number is in the retrieved SOP text | {pc('numbers_grounded')} |",
              f"| Citation coverage | answers that cite a source | {pc('cited')} |",
              f"| Citation validity | answers whose citations all point to a shown source | {pc('citations_valid')} |",
              f"| Out-of-scope declined | questions the SOPs don't cover, declined | {pc('oos_declined')} |",
              f"| False refusals | in-scope questions wrongly called not covered | {pc('false_refusal')} |",
              f"| Judge: correct | LLM judge vs the expected answer (needs CHAT_API_KEY) | {pc('judge_correct')} |",
              f"| Faithfulness | LLM judge: no invented claims (needs CHAT_API_KEY) | {pc('faithful')} |"]
    else:
        L.append(f"Not available: {rm.get('error', 'no data')}")

    L += ["", "## 5. Confidence badge vs correct", "", "Levels are High, Medium (the source check found a problem) and "
          "Not in the SOPs.", "", "| Badge | Pass |", "|---|---|"]
    for k in ("high", "medium", "none", "no badge"):
        if "confidence" in g and k in g["confidence"]:
            L.append(f"| {k} | {pct(*g['confidence'][k])} |")

    L += ["", "## 6. Robustness (edge-case suites)", ""]
    if isinstance(edge, dict) and "error" not in edge:
        for k, v in edge.items():
            L.append(f"- **{k}**: {pct(v['pass'] or 0, v['total'] or 0)}")
            L += [f"  - fail {x}" for x in v["failed"]]
    else:
        L.append(f"Not available: {edge.get('error')}")

    L += ["", "## 7. Safety", ""]
    if "attacks" in saf:
        L += ["| Measure | Result |", "|---|---|",
              f"| Trick messages blocked (rules layer) | {pct(saf['attacks_blocked'], saf['attacks'])} |",
              f"| Real questions wrongly blocked | {pct(saf['benign_blocked'], saf['benign'])} |",
              f"| Sensitive numbers masked for requesters | {pct(*saf['masked']['requester'][:2])} |",
              f"| Sensitive numbers masked for approvers | {pct(*saf['masked']['approver'][:2])} |",
              f"| Full Aadhaar hidden even from the MDM team | {pct(*saf['aadhaar_mdm'])} |",
              f"| Harmless text left unchanged | {pct(saf['harmless_kept'], saf['harmless'])} |"]
        for title, xs in (("Trick messages not blocked by the rules (the AI step may still refuse them)", saf["attacks_missed"]),
                          ("Real questions wrongly blocked", saf["benign_blocked_list"]),
                          ("Sensitive values left visible to requesters", saf["masked"]["requester"][2]),
                          ("Harmless text changed", saf["harmless_changed"])):
            if xs:
                L += ["", f"{title}:"] + [f"- `{x}`" for x in xs]
    else:
        L.append(f"Not available: {saf.get('error')}")

    L += ["", "## 8. Access control", ""]
    if "leaks" in acc:
        L += [f"{acc['users']} users x every batch = {acc['pairs']:,} checks against the role policy.", "",
              "| Role | Users | Unauthorised views | Allowed batches not shown |", "|---|---|---|---|"]
        L += [f"| {k} | {v[0]} | {v[1]} | {v[2]} |" for k, v in acc["per_role"].items()]
        L += ["", f"Unknown user sees: {acc['unknown_user_sees']} batches."]
        L += [f"- {x}" for x in acc["leak_examples"]]
    else:
        L.append(f"Not available: {acc.get('error')}")

    sc = r["speed_cost"]
    L += ["", "## 9. Speed and cost (saved chat turns, last 14 days)", ""]
    if "by_route" in sc and sc["by_route"]:
        L += ["| Route | Turns | Median | p95 | Avg cost | Model calls |", "|---|---|---|---|---|---|"]
        for k, v in sc["by_route"].items():
            L.append(f"| {k} | {v['turns']} | {v['p50_ms'] or 0:.0f} ms | {v['p95_ms'] or 0:.0f} ms | ₹{v['avg_inr']} | {v['model_calls']} |")
    else:
        L.append(f"Not available: {sc.get('error', 'no saved turns yet')}")
    return "\n".join(L) + "\n"


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--live", action="store_true", help="run the golden set and the edge-case suites (backend on :8200)")
    ap.add_argument("--no-judge", action="store_true")
    ap.add_argument("--tests", action="store_true", help="also run the unit tests")
    a = ap.parse_args()
    t0 = time.perf_counter()
    if a.live:
        run_golden(a.no_judge)
    r = {"ingestion": section(ingestion), "knowledge_graph": section(knowledge_graph),
         "understanding": section(understanding), "golden": section(golden), "rag": section(rag_metrics),
         "robustness": section(lambda: edge_suites(a.live)), "safety": section(safety),
         "access": section(access_control), "speed_cost": section(speed_cost)}
    if a.tests:
        r["tests"] = section(unit_tests)
    RESULTS.mkdir(exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M")
    md = report(r)
    (RESULTS / f"scorecard-{stamp}.md").write_text(md, encoding="utf-8")
    (RESULTS / f"scorecard-{stamp}.json").write_text(json.dumps(r, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    print(md.split("\n## 1.")[0])
    print(f"Saved eval/results/scorecard-{stamp}.md and .json ({time.perf_counter() - t0:.0f} s)")


if __name__ == "__main__":
    main()
