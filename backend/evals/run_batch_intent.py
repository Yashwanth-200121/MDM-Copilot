"""Live eval: does the chat understand questions about one batch? Runs every case in batch_questions.yaml through
batch_intent.understand (shortcut, then the real model; the cache is bypassed so the model is really measured) and
writes evals/batch_intent_report.md.

    python -m evals.run_batch_intent [--min-accuracy 0.9]

Exits 1 when accuracy is below the threshold, so it can gate a release."""
from __future__ import annotations

import argparse
import asyncio
import statistics
import sys
import time
from pathlib import Path

import yaml

from app.llm import azure
from app.tracking import batch_intent as bi

HERE = Path(__file__).parent


def _accepted_target_sets(case: dict) -> list[set[str]]:
    t = case.get("targets")
    if not t:
        return []
    if any(isinstance(x, list) for x in t):                # alternatives: [[a, b], [group:X]]
        return [set(x) if isinstance(x, list) else {x} for x in t]
    return [set(t)]


def judge(case: dict, u: bi.Understanding) -> str | None:
    """None when right, else what was wrong."""
    want = case["aspect"] if isinstance(case["aspect"], list) else [case["aspect"]]
    if u.aspect not in want:
        return f"aspect {u.aspect}, expected {' or '.join(want)}"
    sets = _accepted_target_sets(case)
    if u.aspect == "field" and sets and set(u.targets) not in sets:
        return f"targets {u.targets}, expected {' or '.join(str(sorted(s)) for s in sets)}"
    return None


async def run(min_accuracy: float) -> int:
    if not azure.available():
        print("CHAT_API_KEY is not set: this eval needs the chat model.")
        return 2
    bi._cache_get = lambda key: None                      # measure the model, not the cache
    bi._cache_put = lambda key, value: None
    await azure.warm()
    cases = yaml.safe_load((HERE / "batch_questions.yaml").read_text(encoding="utf-8"))["cases"]
    rows, ms = [], []
    for c in cases:
        t0 = time.perf_counter()
        u = await bi.understand(c["q"])
        took = (time.perf_counter() - t0) * 1000
        if u.source == "model":
            ms.append(took)
        rows.append((c, u, judge(c, u), took))
    ok = sum(1 for r in rows if r[2] is None)
    acc = ok / len(rows)
    by_source = {s: sum(1 for r in rows if r[1].source == s) for s in ("shortcut", "model", "rules")}
    lines = [f"# Batch question understanding — {ok}/{len(rows)} right ({acc:.0%})", "",
             f"Answered by: shortcut {by_source['shortcut']}, model {by_source['model']}, "
             f"rules (model failed) {by_source['rules']}.", ""]
    if ms:
        p95 = sorted(ms)[max(0, int(len(ms) * 0.95) - 1)]
        lines += [f"Model latency: median {statistics.median(ms):.0f} ms, p95 {p95:.0f} ms (cache misses only).", ""]
    wrong = [r for r in rows if r[2]]
    if wrong:
        lines += ["## Wrong", "", "| Question | Got | Problem |", "|---|---|---|"]
        lines += [f"| {c['q']} | {u.aspect} {u.targets} ({u.source}) | {err} |" for c, u, err, _ in wrong]
        lines.append("")
    lines += ["## All cases", "", "| | Question | Aspect | Targets | By | ms |", "|---|---|---|---|---|---|"]
    lines += [f"| {'✗' if err else '✓'} | {c['q']} | {u.aspect} | {', '.join(u.targets)} | {u.source} | {took:.0f} |"
              for c, u, err, took in rows]
    (HERE / "batch_intent_report.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(lines[0].lstrip("# "))
    for c, u, err, _ in wrong:
        print(f"  ✗ {c['q']!r}: {err}")
    return 0 if acc >= min_accuracy else 1


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--min-accuracy", type=float, default=0.9)
    sys.exit(asyncio.run(run(ap.parse_args().min_accuracy)))
