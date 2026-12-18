"""Keeps a running API in step with the SOP index, without a restart.

Search itself always reads Qdrant and Neo4j live. A few things are read once and kept in memory to answer fast:
the SOP catalog the search planner uses, the revision history, the off-topic vocabulary and the older approval
tables. Whoever changes the index bumps `app_meta.sop_index.version` (app/sources/index.py: bump_version); this
watcher reads that number every INDEX_WATCH_S seconds and, when it changed, empties those caches so the next
question reloads them. Several API instances each run their own watcher, so they all catch up within that interval.
"""
from __future__ import annotations

import logging
import threading

from app.config import get_settings
from app.db.pg import connect

log = logging.getLogger(__name__)
_seen: int | None = None
_lock = threading.Lock()


def current_version() -> int:
    with connect() as conn:
        row = conn.execute("SELECT value->>'version' FROM app_meta WHERE key='sop_index'").fetchone()
    return int(row[0]) if row and row[0] else 0


def clear_caches() -> list[str]:
    from app.kg import versions
    from app.rag import plan, retrieve
    cleared = []
    for fn in (plan._revisions, plan.catalog, retrieve._doc_freq, versions._stored, versions._rules_of):
        fn.cache_clear()
        cleared.append(f"{fn.__module__}.{fn.__name__}")
    return cleared


def check() -> bool:
    """Clear the caches if the index changed since the last check. True when it did."""
    global _seen
    with _lock:
        v = current_version()
        if _seen is None:
            _seen = v
            return False
        if v == _seen:
            return False
        old, _seen = _seen, v
    clear_caches()
    log.info("SOP index changed (version %s -> %s): in-memory SOP caches reloaded", old, v)
    return True


def start() -> threading.Event:
    stop = threading.Event()

    def loop():
        while not stop.wait(get_settings().index_watch_s):
            try:
                check()
            except Exception as e:      # the database being briefly away must not kill the watcher
                log.debug("index watch: %s", e)

    try:
        check()
    except Exception as e:
        log.warning("index watch: first check failed: %s", e)
    threading.Thread(target=loop, name="sop-index-watch", daemon=True).start()
    return stop
