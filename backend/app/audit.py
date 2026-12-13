"""Append-only JSONL audit of every turn and action (ARCHITECTURE.md §10). No message text beyond 300 chars."""
from __future__ import annotations

import json
import threading
from datetime import datetime
from pathlib import Path

from app.config import REPO_ROOT, get_settings

_lock = threading.Lock()


def write(kind: str, **fields) -> None:
    d = Path(get_settings().audit_dir)
    d = d if d.is_absolute() else REPO_ROOT / d
    d.mkdir(parents=True, exist_ok=True)
    rec = {"at": datetime.now().isoformat(timespec="milliseconds"), "kind": kind, **fields}
    line = json.dumps(rec, ensure_ascii=False, default=str)
    with _lock, open(d / f"audit-{datetime.now():%Y%m%d}.jsonl", "a", encoding="utf-8") as f:
        f.write(line + "\n")
