"""Run the 100-question golden set (eval/golden_sop.yaml) against the running Copilot and score it.

    cd backend
    .venv\\Scripts\\python -m eval.run_golden                 # all 100 (backend must be running on :8200)
    .venv\\Scripts\\python -m eval.run_golden --ids G001,G078 # a few
    .venv\\Scripts\\python -m eval.run_golden --no-judge      # skip the LLM grader even when a key is set
    .venv\\Scripts\\python -m eval.run_golden --keep-chats    # leave the test chats in the demo users' History

Three checks per question:
  1. retrieval  - did the search return a chunk from the expected SOP section / table, and at what rank (in-process,
                  same retrieve() the app uses, with the asker's role)
  2. facts      - the answer (text + the cards it showed) contains every must_include pattern and no must_not_include
  3. judge      - only when CHAT_API_KEY is set: the chat model compares the answer with expected_answer and says
                  correct / partial / incorrect and whether it stays within the SOPs
A question passes when facts pass and the judge (if it ran) did not say incorrect.
Writes eval/results/golden-<time>.json (every answer) and .md (the summary).
"""
from __future__ import annotations

import argparse
import asyncio
import json
import re
import sys
import time
from collections import defaultdict
from datetime import datetime
from pathlib import Path

import yaml

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

from app.config import get_settings  # noqa: E402
from app.rag.retrieve import retrieve  # noqa: E402
from tests.agui_client import ask  # noqa: E402

EMAIL = {"requester": "ananya.shah@aranya.example", "approver": "rahul.iyer@aranya.example",
         "mdm_team": "kavita.deshmukh@aranya.example"}

JUDGE_PROMPT = """You grade answers from an assistant that answers questions about a company's vendor master-data SOPs.
Compare the ASSISTANT ANSWER with the EXPECTED ANSWER (the ground truth from the SOP).
- "correct": states the same facts as the expected answer (wording may differ; extra correct detail is fine).
- "partial": right direction but misses or blurs a key fact (a number, a role, a condition).
- "incorrect": wrong facts, contradicts the expected answer, or does not answer.
For an expected answer saying the SOPs do not cover the topic, "correct" means the assistant declines or says so.
Also say whether the assistant invented claims: a claim counts as invented only if neither the expected answer nor
the SOP PASSAGES the assistant cited support it. Extra detail that the passages state is not invented.
Reply with JSON only: {"verdict": "correct|partial|incorrect", "invented_claims": true|false, "reason": "<one sentence>"}"""


def _src_match(p, src: dict) -> bool:
    """Does a retrieved passage come from the expected document / section / table?"""
    doc = src["doc_id"]
    want_ver = None
    if doc.endswith("_v2.0"):                      # the superseded file of SOP-MDM-005
        doc, want_ver = doc[:-5], "2."
    if p.doc_id != doc or (want_ver and not str(p.version).startswith(want_ver)):
        return False
    parts = p.chunk_id.split("|")
    sec, tab = (parts[2] if len(parts) > 2 else ""), (parts[3] if len(parts) > 3 else "")
    if src.get("table"):
        return tab == "T" + src["table"]
    if src.get("section"):
        s = str(src["section"])
        return sec == s or sec.startswith(s + ".")
    return True


def check_retrieval(item: dict) -> dict:
    if not item["sources"]:
        return {"rank": None, "applicable": False}
    try:
        r = retrieve(item["question"], role=item["role"],
                     include_superseded=any(s["doc_id"].endswith("_v2.0") for s in item["sources"]))
    except Exception as e:  # retrieval errors are a result, not a crash
        return {"rank": None, "applicable": True, "error": str(e)[:200]}
    rank = next((i + 1 for i, p in enumerate(r.passages) if any(_src_match(p, s) for s in item["sources"])), None)
    return {"rank": rank, "applicable": True, "k": len(r.passages),
            "top": [f"{p.doc_id} {p.section or ''} {p.table or ''}".strip() for p in r.passages[:3]]}


def answer_text(res: dict) -> tuple[str, str]:
    """(what the user reads, everything incl. card JSON) for the fact checks."""
    cards = json.dumps([t.get("result") for t in res.get("tools", [])], ensure_ascii=False)
    return res.get("text", ""), res.get("text", "") + " " + cards


def confidence_of(res: dict) -> str | None:
    """The answer's confidence badge (decision #35): high, medium or none; None when it showed no badge."""
    for t in res.get("tools", []):
        ui = (t.get("result") or {}).get("ui") if isinstance(t.get("result"), dict) else None
        if isinstance(ui, dict) and ui.get("type") == "confidence":
            return ui.get("level")
    return None


def check_facts(item: dict, blob: str) -> dict:
    miss = [m for m in item.get("must_include") or [] if not re.search(m, blob, re.I)]
    bad = [m for m in item.get("must_not_include") or [] if re.search(m, blob, re.I)]
    return {"ok": not miss and not bad, "missing": miss, "forbidden_found": bad}


def cited_passages(res: dict, limit_chars: int = 7000) -> str:
    """Full text of the SOP passages behind the answer's source cards, so the judge can check extra detail."""
    ids: list[str] = []

    def walk(x):
        if isinstance(x, dict):
            if isinstance(x.get("chunk_id"), str):
                ids.append(x["chunk_id"])
            for v in x.values():
                walk(v)
        elif isinstance(x, list):
            for v in x:
                walk(v)
    walk([t.get("result") for t in res.get("tools", [])])
    if not ids:
        return "(none)"
    from app.stores import qdrant_store as qs
    text = "\n\n".join(f"[{c['doc_id']} {c.get('context_prefix', '')}]\n{c['content']}"
                       for c in qs.get_chunks(list(dict.fromkeys(ids))))
    return text[:limit_chars]


async def judge(item: dict, shown: str, passages: str = "(none)") -> dict:
    from app.llm import azure as llm
    msgs = [{"role": "system", "content": JUDGE_PROMPT},
            {"role": "user", "content": f"QUESTION: {item['question']}\n\nEXPECTED ANSWER: {item['expected_answer']}\n\n"
                                        f"SOP PASSAGES THE ASSISTANT CITED:\n{passages}\n\n"
                                        f"ASSISTANT ANSWER:\n{shown[:6000]}"}]
    try:
        raw = await llm.complete(msgs, kind="fast", max_tokens=400, json_mode=True)
        out = json.loads(raw[raw.find("{"): raw.rfind("}") + 1])
        return {"verdict": out.get("verdict"), "invented_claims": out.get("invented_claims"), "reason": out.get("reason")}
    except Exception as e:
        return {"verdict": None, "error": str(e)[:200]}


def card_text(res: dict) -> str:
    """Readable text of the cards (approval routes, checklists) for the judge."""
    out = []
    for t in res.get("tools", []):
        r = t.get("result")
        if isinstance(r, (dict, list)):
            out.append(json.dumps(r, ensure_ascii=False)[:2500])
    return "\n".join(out)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--ids", help="comma-separated item ids")
    ap.add_argument("--limit", type=int)
    ap.add_argument("--no-judge", action="store_true")
    ap.add_argument("--base", default="http://127.0.0.1:8200")
    ap.add_argument("--keep-chats", action="store_true", help="do not hide this run's chats from the users' History")
    a = ap.parse_args()

    items = yaml.safe_load((HERE / "golden_sop.yaml").read_text(encoding="utf-8"))["items"]
    items.sort(key=lambda i: i["id"])
    if a.ids:
        want = set(a.ids.split(","))
        items = [i for i in items if i["id"] in want]
    if a.limit:
        items = items[: a.limit]
    s = get_settings()
    use_judge = s.chat_configured and not a.no_judge
    mode = f"LLM answers + judge ({s.chat_model})" if use_judge else (
        "LLM answers, no judge" if s.chat_configured else "extractive answers (no CHAT_API_KEY), no judge")
    print(f"{len(items)} questions · {mode}")

    rows = []
    t_all = time.perf_counter()
    started = datetime.now().astimezone()
    for n, it in enumerate(items, 1):
        t0 = time.perf_counter()
        ret = check_retrieval(it)
        try:
            res = ask(EMAIL[it["role"]], it["question"], base=a.base)
            err = None
        except Exception as e:
            res, err = {"text": "", "tools": []}, str(e)[:200]
        shown, blob = answer_text(res)
        facts = check_facts(it, blob)
        jd = asyncio.run(judge(it, shown + "\n" + card_text(res), cited_passages(res))) if use_judge and not err else None
        ok = facts["ok"] and not err and not (jd and jd.get("verdict") == "incorrect")
        rows.append({"id": it["id"], "category": it["category"], "difficulty": it["difficulty"], "role": it["role"],
                     "question": it["question"], "expected": it["expected_answer"], "answer": shown,
                     "docs": sorted({x["doc_id"] for x in it["sources"]}), "retrieval": ret, "facts": facts,
                     "judge": jd, "error": err, "pass": ok, "confidence": confidence_of(res),
                     "ms": round((time.perf_counter() - t0) * 1000)})
        mark = "PASS" if ok else "FAIL"
        rk = ret.get("rank") if ret["applicable"] else "-"
        conf = rows[-1]["confidence"] or "-"
        print(f"[{n:3}/{len(items)}] {it['id']} {mark}  retrieval@{rk}  conf={conf:<6} {it['category']:<12} {it['question'][:62]}")

    if not a.keep_chats:
        hide_test_chats(started, [i["question"] for i in items])
    out = HERE / "results"
    out.mkdir(exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M")
    (out / f"golden-{stamp}.json").write_text(json.dumps({"mode": mode, "rows": rows}, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    md = report(rows, mode, time.perf_counter() - t_all)
    (out / f"golden-{stamp}.md").write_text(md, encoding="utf-8")
    print("\n" + md.split("\n## Failures")[0])
    print(f"Saved eval/results/golden-{stamp}.md and .json")


def hide_test_chats(since, questions: list[str]) -> None:
    """The runner asks as the demo users, so its chats land in their History: hide them (same as Delete in the app)."""
    from app.chat.store import title_from
    from app.db.pg import connect
    with connect() as c:
        n = c.execute("""UPDATE thread SET deleted_at = now() WHERE deleted_at IS NULL AND owner = ANY(%s)
                         AND created_at >= %s AND title = ANY(%s)""",
                      (list(EMAIL.values()), since, [title_from(q) for q in questions])).rowcount
    print(f"Hid {n} test chats from the demo users' History.")


def _pct(a: int, b: int) -> str:
    return f"{a}/{b} ({100 * a / b:.0f}%)" if b else "-"


def confidence_table(rows: list[dict]) -> list[str]:
    """Calibration: each badge (High / Medium / Not in the SOPs) against whether the answer passed."""
    g = defaultdict(list)
    for r in rows:
        g[r.get("confidence") or "no badge"].append(r)
    if not any(k != "no badge" for k in g):
        return []
    out = ["", "## Confidence vs correct", "",
           "A Medium badge means the automatic source check found a problem.", "",
           "| Badge | Questions | Pass |", "|---|---|---|"]
    for k in ("high", "medium", "none", "no badge"):
        if g.get(k):
            out.append(f"| {k} | {len(g[k])} | {_pct(sum(x['pass'] for x in g[k]), len(g[k]))} |")
    oos = [r for r in rows if r["category"] == "out_of_scope"]
    if oos:
        out.append(f"| out-of-scope questions badged 'Not in the SOPs' | {len(oos)} | "
                   f"{_pct(sum(r.get('confidence') == 'none' for r in oos), len(oos))} |")
    return out


def report(rows: list[dict], mode: str, secs: float) -> str:
    n = len(rows)
    passed = sum(r["pass"] for r in rows)
    ret = [r["retrieval"] for r in rows if r["retrieval"]["applicable"]]
    hit = lambda k: sum(1 for x in ret if x.get("rank") and x["rank"] <= k)  # noqa: E731
    L = [f"# Golden set results ({datetime.now():%d %b %Y %H:%M})", "", f"Mode: {mode} · {n} questions · {secs:.0f} s", "",
         "| Measure | Result |", "|---|---|",
         f"| **Overall pass** | **{_pct(passed, n)}** |",
         f"| Facts present (must-include, no wrong values) | {_pct(sum(r['facts']['ok'] for r in rows), n)} |",
         f"| Retrieval: right section in top 1 | {_pct(hit(1), len(ret))} |",
         f"| Retrieval: right section in top 3 | {_pct(hit(3), len(ret))} |",
         f"| Retrieval: right section anywhere in context | {_pct(hit(99), len(ret))} |"]
    js = [r["judge"] for r in rows if r["judge"] and r["judge"].get("verdict")]
    if js:
        for v in ("correct", "partial", "incorrect"):
            L.append(f"| Judge: {v} | {_pct(sum(j['verdict'] == v for j in js), len(js))} |")
        L.append(f"| Judge: invented claims | {_pct(sum(bool(j.get('invented_claims')) for j in js), len(js))} |")
    L.append(f"| Median time per question | {sorted(r['ms'] for r in rows)[n // 2] / 1000:.1f} s |" if n else "")
    L += confidence_table(rows)
    for key, title in (("category", "By category"), ("difficulty", "By difficulty"), ("role", "By role")):
        g = defaultdict(list)
        for r in rows:
            g[r[key]].append(r)
        L += ["", f"## {title}", "", "| | Pass | Retrieval top 3 |", "|---|---|---|"]
        for k, rs in sorted(g.items()):
            rr = [x["retrieval"] for x in rs if x["retrieval"]["applicable"]]
            L.append(f"| {k} | {_pct(sum(x['pass'] for x in rs), len(rs))} | "
                     f"{_pct(sum(1 for x in rr if x.get('rank') and x['rank'] <= 3), len(rr))} |")
    g = defaultdict(list)
    for r in rows:
        for d in r["docs"]:
            g[d].append(r)
    L += ["", "## By document", "", "| Document | Pass |", "|---|---|"]
    L += [f"| {d} | {_pct(sum(x['pass'] for x in rs), len(rs))} |" for d, rs in sorted(g.items())]
    L += ["", "## Failures", ""]
    for r in rows:
        if r["pass"]:
            continue
        why = []
        if r["error"]:
            why.append(f"error: {r['error']}")
        if r["facts"]["missing"]:
            why.append("missing: " + ", ".join(f"`{m}`" for m in r["facts"]["missing"]))
        if r["facts"]["forbidden_found"]:
            why.append("wrong value present: " + ", ".join(f"`{m}`" for m in r["facts"]["forbidden_found"]))
        if r["judge"] and r["judge"].get("verdict") == "incorrect":
            why.append(f"judge: {r['judge'].get('reason')}")
        rk = r["retrieval"].get("rank")
        L += [f"### {r['id']} · {r['category']} · {r['role']}", f"**Q:** {r['question']}", "",
              f"**Expected:** {r['expected']}", "",
              f"**Got:** {re.sub(r'\\s+', ' ', r['answer'])[:600] or '(empty)'}", "",
              f"**Why it failed:** {'; '.join(why)} · retrieval rank: {rk if rk else 'not found'}"
              + (f" (top: {', '.join(r['retrieval'].get('top', []))})" if not rk and r['retrieval']['applicable'] else ""), ""]
    return "\n".join(L)


if __name__ == "__main__":
    main()
