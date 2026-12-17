"""Live eval: is each chat turn routed to the right path? Runs router_questions.yaml through router.understand (rules
when sure, else the real model; the cache is bypassed) and writes evals/router_report.md.

    python -m evals.run_router [--min-accuracy 0.9]

Exits 1 when accuracy is below the threshold."""
from __future__ import annotations

import argparse
import asyncio
import statistics
import sys
import time
from pathlib import Path

import yaml

from app.agent import router
from app.llm import azure
from app.tracking import batch_intent as bi

HERE = Path(__file__).parent
PREV = [{"role": "user", "content": "Where is batch 3872?"},
        {"role": "assistant", "content": "BATCH-2026-003872 (Shree Ganesh Hydraulics Pvt Ltd) is in progress with R. Iyer."}]


def judge(case: dict, r: router.Route) -> str | None:
    want = case["intent"] if isinstance(case["intent"], list) else [case["intent"]]
    if r.intent not in want:
        return f"intent {r.intent}, expected {' or '.join(want)}"
    if case.get("batch") and r.cr_ids[:1] != [case["batch"]]:
        return f"batch {r.cr_ids}, expected {case['batch']}"
    if case.get("mode") and r.mode not in (case["mode"], None):
        return f"list {r.mode}, expected {case['mode']}"
    if case.get("sla") and r.sla not in (case["sla"], None):
        return f"sla {r.sla}, expected {case['sla']}"
    return None


async def run(min_accuracy: float) -> int:
    if not azure.available():
        print("CHAT_API_KEY is not set: this eval needs the chat model.")
        return 2
    bi._cache_get = lambda key: None
    bi._cache_put = lambda key, value: None
    await azure.warm()
    cases = yaml.safe_load((HERE / "router_questions.yaml").read_text(encoding="utf-8"))["cases"]
    rows, ms = [], []
    for c in cases:
        t0 = time.perf_counter()
        r = await router.understand(c["q"], PREV if c.get("prev") else [])
        took = (time.perf_counter() - t0) * 1000
        if r.reason == "model":
            ms.append(took)
        rows.append((c, r, judge(c, r), took))
    ok = sum(1 for x in rows if x[2] is None)
    acc = ok / len(rows)
    by = {s: sum(1 for x in rows if x[1].reason == s) for s in ("rules", "model")}
    lines = [f"# Routing — {ok}/{len(rows)} right ({acc:.0%})", "",
             f"Decided by: rules {by['rules']}, model {by['model']} (a model failure falls back to rules).", ""]
    if ms:
        p95 = sorted(ms)[max(0, int(len(ms) * 0.95) - 1)]
        lines += [f"Model latency: median {statistics.median(ms):.0f} ms, p95 {p95:.0f} ms.", ""]
    wrong = [x for x in rows if x[2]]
    if wrong:
        lines += ["## Wrong", "", "| Message | Got | Problem |", "|---|---|---|"]
        lines += [f"| {c['q']} | {r.intent} {r.cr_ids} ({r.reason}) | {err} |" for c, r, err, _ in wrong]
        lines.append("")
    lines += ["## All cases", "", "| | Message | Intent | Batch | List / SLA | By | ms |", "|---|---|---|---|---|---|---|"]
    lines += [f"| {'✗' if err else '✓'} | {c['q']} | {r.intent} | {', '.join(r.cr_ids)} | {r.mode or r.sla or ''} | "
              f"{r.reason} | {took:.0f} |" for c, r, err, took in rows]
    (HERE / "router_report.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(lines[0].lstrip("# "))
    for c, r, err, _ in wrong:
        print(f"  ✗ {c['q']!r}: {err}")
    return 0 if acc >= min_accuracy else 1


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--min-accuracy", type=float, default=0.9)
    sys.exit(asyncio.run(run(ap.parse_args().min_accuracy)))
