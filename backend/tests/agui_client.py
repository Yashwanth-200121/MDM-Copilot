"""Tiny AG-UI client for smoke tests and evals: signs scope headers like the Node runtime and prints the events.

python -m tests.agui_client ananya.shah@aranya.example "Where is CR-2026-003872?"
"""
from __future__ import annotations

import json
import sys
import time
import uuid

import httpx

from app.config import get_settings
from app.scope import sign, signing_key

ROLES = json.loads((__import__("app.config", fromlist=["REPO_ROOT"]).REPO_ROOT / "data/mock/entitlements.dev.json")
                   .read_text(encoding="utf-8"))


def headers(email: str) -> dict:
    role = ROLES[email]["role"]
    iat = int(time.time())
    return {"x-internal-token": get_settings().internal_token.get_secret_value() or "dev", "x-user-email": email,
            "x-user-role": role, "x-scope-iat": str(iat), "x-scope-sig": sign(email, role, iat, signing_key()),
            "accept": "text/event-stream"}


def ask(email: str, text: str, history: list[dict] | None = None, base: str = "http://127.0.0.1:8200") -> dict:
    msgs = (history or []) + [{"id": uuid.uuid4().hex, "role": "user", "content": text}]
    body = {"threadId": "t_" + uuid.uuid4().hex[:8], "runId": "r_" + uuid.uuid4().hex[:8], "messages": msgs,
            "tools": [], "context": [], "state": {}, "forwardedProps": {}}
    out = {"tools": [], "text": "", "events": [], "first_event_ms": None, "first_text_ms": None}
    t0 = time.perf_counter()
    with httpx.Client(trust_env=False, timeout=60) as cl, cl.stream("POST", f"{base}/agent", json=body, headers=headers(email)) as r:
        r.raise_for_status()
        for line in r.iter_lines():
            if not line.startswith("data:"):
                continue
            ev = json.loads(line[5:])
            ms = round((time.perf_counter() - t0) * 1000)
            out["events"].append(ev["type"])
            if ev["type"] == "TOOL_CALL_START":
                out["tools"].append({"name": ev["toolCallName"]})
                out["first_event_ms"] = out["first_event_ms"] or ms
            elif ev["type"] == "TOOL_CALL_RESULT":
                out["tools"][-1]["result"] = json.loads(ev["content"])
            elif ev["type"] == "TEXT_MESSAGE_CONTENT":
                out["text"] += ev["delta"]
                out["first_text_ms"] = out["first_text_ms"] or ms
            elif ev["type"] == "RUN_ERROR":
                out["error"] = ev
    out["total_ms"] = round((time.perf_counter() - t0) * 1000)
    return out


if __name__ == "__main__":
    res = ask(sys.argv[1], " ".join(sys.argv[2:]))
    for t in res["tools"]:
        ui = (t.get("result") or {}).get("ui") or {}
        print("TOOL", t["name"], ui.get("type"), json.dumps(ui, ensure_ascii=False)[:300])
    print("TEXT", res["text"])
    print({k: res[k] for k in ("first_event_ms", "first_text_ms", "total_ms")}, res.get("error", ""))
