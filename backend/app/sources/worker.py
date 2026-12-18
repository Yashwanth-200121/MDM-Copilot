"""SOP library worker. Indexing never runs inside a chat request:

  embedded (INGEST_WORKER=embedded, default)  the API starts this worker as a separate, lower-priority Python
      process and restarts it if it stops. Parsing a PDF's tables is CPU-heavy; in its own process it cannot hold up
      the API's event loop or its Python GIL, and a crash there cannot take the API down. The worker exits by itself
      when the API process that started it is gone, so restarts never leave stray workers behind.
  external (INGEST_WORKER=external)  run `python -m app.sources.worker` yourself: the production shape, one or more
      worker containers next to the API (the queue is safe for several workers).

  python -m app.sources.worker               work through the queue until stopped (external mode)
  python -m app.sources.worker --once        work through what is queued now, then exit
  python -m app.sources.worker --job 42      run one job that is already claimed (debugging)
  python -m app.sources.worker --sync sop-folder   queue a sync of one connector
"""
from __future__ import annotations

import argparse
import logging
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

from app.config import get_settings
from app.sources import jobs as q

log = logging.getLogger("mdm_copilot.worker")
BACKEND_DIR = Path(__file__).resolve().parents[2]


def run_claimed(job: dict) -> bool:
    """Run one claimed job in this process; records done / failed. True on success."""
    from app.sources import pipeline
    stop = threading.Event()

    def beat():
        while not stop.wait(30):
            try:
                q.heartbeat(job["id"])
            except Exception:
                pass

    threading.Thread(target=beat, daemon=True).start()
    try:
        result = pipeline.run(job)
        q.done(job["id"], result)
        log.info("job %s %s done: %s", job["id"], job["kind"], {k: result.get(k) for k in ("doc_key", "queued", "chunks") if k in result})
        return True
    except pipeline.JobError as e:
        q.failed(job["id"], str(e))
        log.warning("job %s %s failed: %s", job["id"], job["kind"], e)
    except Exception as e:
        log.exception("job %s %s crashed", job["id"], job["kind"])
        q.failed(job["id"], f"Unexpected error: {e}")
    finally:
        stop.set()
    return False


def _queue_due_syncs() -> None:
    for cid in q.due_syncs():
        q.enqueue("sync", connector_id=cid, user="scheduler")


# ------------------------------------------------------------------------------------------------ embedded mode
def _alive(pid: int) -> bool:
    if os.name == "nt":
        import ctypes
        k = ctypes.windll.kernel32
        h = k.OpenProcess(0x1000, False, pid)          # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return False
        code = ctypes.c_ulong()
        ok = k.GetExitCodeProcess(h, ctypes.byref(code))
        k.CloseHandle(h)
        return bool(ok) and code.value == 259          # STILL_ACTIVE
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def start_embedded() -> threading.Event:
    """Run the worker loop in a child process at lower priority; restart it if it stops (with a growing pause)."""
    stop = threading.Event()

    def supervise():
        backoff = 2.0
        while not stop.is_set():
            kw: dict = {"cwd": str(BACKEND_DIR)}
            if os.name == "nt":
                kw["creationflags"] = subprocess.BELOW_NORMAL_PRIORITY_CLASS
            else:
                kw["preexec_fn"] = lambda: os.nice(10)
            started = time.time()
            proc = subprocess.Popen([sys.executable, "-m", "app.sources.worker", "--parent", str(os.getpid())], **kw)
            log.info("SOP worker process %s started", proc.pid)
            while proc.poll() is None:
                if stop.wait(1):
                    proc.terminate()
                    try:
                        proc.wait(10)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                    return
            log.warning("SOP worker process stopped (exit %s); restarting", proc.returncode)
            backoff = 2.0 if time.time() - started > 60 else min(backoff * 2, 60)
            stop.wait(backoff)

    threading.Thread(target=supervise, name="sop-worker-supervisor", daemon=True).start()
    return stop


# ----------------------------------------------------------------------------------------------------------- CLI
def main(argv=None) -> int:
    logging.basicConfig(level=get_settings().log_level, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    ap = argparse.ArgumentParser()
    ap.add_argument("--job", type=int)
    ap.add_argument("--once", action="store_true")
    ap.add_argument("--sync")
    ap.add_argument("--parent", type=int, help="exit when this process (the API that started us) is gone")
    a = ap.parse_args(argv)
    from app.db.pg import migrate
    if a.job:
        job = q.get_job(a.job)
        if not job or job["state"] != "running":
            log.error("job %s is not claimed", a.job)
            return 2
        return 0 if run_claimed(job) else 1
    migrate()
    q.ensure_connectors()
    if a.sync:
        print("queued sync job", q.enqueue("sync", connector_id=a.sync, user="cli"))
        if not a.once:
            return 0
    q.requeue_stale()
    last_sched = 0.0
    log.info("SOP worker ready (pid %s)", os.getpid())
    while True:
        if a.parent and not _alive(a.parent):
            log.info("API process %s is gone; worker exits", a.parent)
            return 0
        if not a.once and time.time() - last_sched > 60:
            last_sched = time.time()
            q.requeue_stale()
            _queue_due_syncs()
        job = q.claim()
        if not job:
            if a.once:
                return 0
            time.sleep(get_settings().ingest_poll_s)
            continue
        run_claimed(job)


if __name__ == "__main__":
    sys.exit(main())
