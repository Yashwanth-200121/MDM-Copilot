"""Learning from votes, gated by the MDM team.

1. Capture. A thumbs up or down on an answer (POST /api/threads/{id}/feedback) queues the turn as a *pending*
   example: the question, the route it took, the answer, and the SOP passages it cited (with their SOP version).
   A pending example changes nothing.
2. Review. An MDM team member approves or rejects it (app/api/learning.py). On approval they choose what it teaches:
   - use_route: the right route for questions like it (a thumbs down usually means the route was wrong);
   - use_passages: the passages that answer it.
3. Use. Approved examples steer later turns:
   - route_for(): the same question (same wording once batch numbers are removed, same follow-up context) takes
     the approved route, before the rules or the model;
   - route_examples(): the most similar approved questions go into the router model's prompt as worked examples;
   - boost_passages(): a question close in meaning to an approved one gets its passages first in the SOP search, but
     only while each passage's SOP version is still the effective one. A new SOP version retires the boost on its
     own; the example stays listed so the team can re-check it.
Approved examples are read from Postgres and kept in memory for CACHE_S seconds (refreshed at once after a review)."""
from __future__ import annotations

import logging
import re
import threading
import time

import numpy as np
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from app.db.pg import connect

log = logging.getLogger(__name__)

CACHE_S = 30
BOOST_MIN_SIMILARITY = 0.86       # cosine between the question and an approved one (text-embedding-3-large, 1024-d)
FEW_SHOT_MAX = 4
FEW_SHOT_MIN_OVERLAP = 0.34       # word overlap (Jaccard) for a router example to be shown
ROUTES = ("sop", "status", "status_list", "sla_list", "check", "remind", "escalate", "search", "smalltalk", "help")

_lock = threading.Lock()
_cache: dict = {"at": 0.0, "rows": [], "rev": "0"}

_STOP = frozenset("a an the is are was were be to of for in on at by with and or my me i we our you your it this that "
                  "what which who whom how when where why do does did can could should would will please".split())


def shape_of(text: str, had_batch: bool) -> str:
    """The exact-match key: the question in lower case without punctuation or batch numbers, plus whether a batch
    was discussed before it ("who holds it?" means something else with and without one)."""
    from app.tracking.catalog import normalize, strip_batch_refs
    return ("prev|" if had_batch else "noprev|") + normalize(strip_batch_refs(text, " batch "))


def _words(text: str) -> set[str]:
    from app.tracking.catalog import normalize, strip_batch_refs
    return {w for w in normalize(strip_batch_refs(text, " ")).split() if w not in _STOP and len(w) > 1}


# ---------------------------------------------------------------- 1. capture

def capture(owner: str, role: str, thread_id: str, message_id: str, vote: str, comment: str | None = None) -> int | None:
    """Queue the answered turn behind `message_id` for review. One example per turn: a second vote on the same turn
    updates it while it is still pending, and leaves a reviewed one alone. Returns the example id, or None when the
    turn can't be found (an answer from before turns were recorded) or was not a real answer."""
    with connect() as conn:
        conn.row_factory = dict_row
        t = conn.execute("""SELECT c.run_id, c.question, c.intent, c.meta, c.message_ids, t.messages
                            FROM chat_turn c JOIN thread t ON t.thread_id = c.thread_id
                            WHERE c.thread_id = %s AND c.owner = %s AND %s = ANY(c.message_ids)""",
                         (thread_id, owner, message_id)).fetchone()
        if t is None or not (t["question"] or "").strip():
            return None
        meta = t["meta"] or {}
        if (t["intent"] or meta.get("route")) == "refused":
            return None                                   # a refused request is not something to learn from
        ids = set(t["message_ids"])
        answer = "\n\n".join((m.get("content") or "") for m in t["messages"] or []
                             if m.get("id") in ids and m.get("role") == "assistant" and m.get("content")).strip()
        passages = _passages(meta.get("chunks") or [], answer)
        existing = conn.execute("SELECT id, state FROM learned_example WHERE thread_id = %s AND run_id = %s",
                                (thread_id, t["run_id"])).fetchone()
        if existing:
            if existing["state"] == "pending":
                conn.execute("UPDATE learned_example SET vote = %s, comment = coalesce(%s, comment), updated_at = now() "
                             "WHERE id = %s", (vote, comment, existing["id"]))
            return existing["id"]
        had_batch = bool(meta.get("had_batch"))
        row = conn.execute("""INSERT INTO learned_example (thread_id, message_id, run_id, vote, comment, submitted_by,
                                submitted_role, question, answer, route, router, had_batch, shape, passages)
                              VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                              ON CONFLICT (thread_id, message_id) DO NOTHING RETURNING id""",
                           (thread_id, message_id, t["run_id"], vote, comment, owner, role, t["question"], answer[:8000],
                            t["intent"] or meta.get("route") or "", meta.get("router"), had_batch,
                            shape_of(t["question"], had_batch), Jsonb(passages))).fetchone()
        return row["id"] if row else None


def _passages(chunk_ids: list[str], answer: str) -> list[dict]:
    """The turn's sources with their SOP version, the cited ones ([S1] in the answer) marked."""
    if not chunk_ids:
        return []
    cited = {int(n) for n in re.findall(r"\[S(\d+)\]", answer)}
    try:
        from app.stores import qdrant_store as qs
        payloads = {p["chunk_id"]: p for p in qs.get_chunks(list(chunk_ids))}
    except Exception as e:                               # the vote must still be recorded
        log.warning("passages of a voted answer not looked up: %s", e)
        payloads = {}
    out = []
    for i, c in enumerate(chunk_ids, start=1):
        p = payloads.get(c, {})
        sec = f"§{p['section_number']} {p.get('section_title') or ''}".strip() if p.get("section_number") else ""
        tab = f"Table {p['table_number']}" if p.get("table_number") else ""
        out.append({"chunk_id": c, "source_id": f"S{i}", "doc_id": p.get("doc_id"), "version": p.get("version"),
                    "label": " · ".join(x for x in (f"{p.get('doc_id', '')} v{p.get('version', '')}".strip(), sec, tab) if x),
                    "cited": i in cited})
    return out


# ---------------------------------------------------------------- 2. review

def list_examples(state: str = "pending", limit: int = 200) -> list[dict]:
    with connect() as conn:
        conn.row_factory = dict_row
        rows = conn.execute("""SELECT id, thread_id, vote, comment, submitted_by, submitted_role, question, answer, route,
                                      router, had_batch, passages, state, use_route, correct_route, use_passages,
                                      chosen_chunks, reviewer, review_note, reviewed_at, created_at, updated_at
                               FROM learned_example WHERE state = %s ORDER BY updated_at DESC LIMIT %s""",
                            (state, limit)).fetchall()
    for r in rows:
        for k in ("reviewed_at", "created_at", "updated_at"):
            r[k] = r[k].isoformat() if r[k] else None
        if r["passages"]:
            live = _live_versions([p["chunk_id"] for p in r["passages"]])
            for p in r["passages"]:
                p["current"] = live.get(p["chunk_id"]) == p.get("version") if p.get("version") else False
    return rows


def counts() -> dict:
    with connect() as conn:
        rows = conn.execute("SELECT state, vote, count(*) FROM learned_example GROUP BY state, vote").fetchall()
    out = {s: 0 for s in ("pending", "approved", "rejected", "retired")}
    down = 0
    for state, vote, n in rows:
        out[state] += n
        if state == "pending" and vote == "down":
            down += n
    return {**out, "pending_down": down}


class ReviewError(ValueError):
    pass


def approve(example_id: int, reviewer: str, *, use_route: bool, route: str | None, use_passages: bool,
            chunks: list[str] | None, note: str | None) -> dict:
    if not (use_route or use_passages):
        raise ReviewError("Choose what this example teaches: the route, the passages, or both.")
    with connect() as conn:
        conn.row_factory = dict_row
        ex = conn.execute("SELECT * FROM learned_example WHERE id = %s", (example_id,)).fetchone()
        if ex is None:
            raise ReviewError("Example not found.")
        route = route or ex["route"]
        if use_route and route not in ROUTES:
            raise ReviewError(f"Unknown route '{route}'.")
        known = {p["chunk_id"] for p in ex["passages"] or []}
        chosen = [c for c in (chunks if chunks is not None else
                              [p["chunk_id"] for p in ex["passages"] or [] if p.get("cited")]) if c in known]
        if use_passages:
            if (route if use_route else ex["route"]) != "sop":
                raise ReviewError("Passages can only be taught for SOP questions.")
            if not chosen:
                raise ReviewError("Pick at least one passage that answers the question.")
        emb = _embed(ex["question"]) if use_passages else None
        if use_passages and emb is None:
            raise ReviewError("Embeddings are not available, so passages can't be matched to new questions.")
        conn.execute("""UPDATE learned_example SET state = 'approved', use_route = %s, correct_route = %s,
                          use_passages = %s, chosen_chunks = %s, embedding = %s, reviewer = %s, review_note = %s,
                          reviewed_at = now(), updated_at = now() WHERE id = %s""",
                     (use_route, route if use_route else None, use_passages, chosen if use_passages else [],
                      Jsonb(emb) if emb is not None else None, reviewer, note, example_id))
    invalidate()
    return {"id": example_id, "state": "approved"}


def set_state(example_id: int, reviewer: str, state: str, note: str | None = None) -> dict:
    """reject (pending -> rejected), retire (approved -> retired), reopen (rejected / retired -> pending)."""
    allowed = {"rejected": ("pending",), "retired": ("approved",), "pending": ("rejected", "retired")}[state]
    with connect() as conn:
        n = conn.execute("""UPDATE learned_example SET state = %s, reviewer = %s, review_note = coalesce(%s, review_note),
                              reviewed_at = now(), updated_at = now() WHERE id = %s AND state = ANY(%s)""",
                         (state, reviewer, note, example_id, list(allowed))).rowcount
    if not n:
        raise ReviewError("Example not found, or not in a state that allows this.")
    invalidate()
    return {"id": example_id, "state": state}


def _embed(text: str) -> list[float] | None:
    from app.rag.retrieve import _embed_query
    v = _embed_query(text)
    return [round(float(x), 6) for x in v] if v is not None else None


def _live_versions(chunk_ids: list[str]) -> dict[str, str]:
    """chunk_id -> version, for chunks whose document is still the effective version."""
    try:
        from app.stores import qdrant_store as qs
        return {p["chunk_id"]: p.get("version") for p in qs.get_chunks(chunk_ids) if p.get("status") == "effective"}
    except Exception:
        return {}


# ---------------------------------------------------------------- 3. use

def invalidate() -> None:
    with _lock:
        _cache["at"] = 0.0


def _approved() -> list[dict]:
    now = time.monotonic()
    with _lock:
        if now - _cache["at"] < CACHE_S:
            return _cache["rows"]
    try:
        with connect() as conn:
            conn.row_factory = dict_row
            rows = conn.execute("""SELECT id, question, shape, had_batch, use_route, correct_route, use_passages,
                                          chosen_chunks, passages, embedding, reviewed_at
                                   FROM learned_example WHERE state = 'approved' ORDER BY reviewed_at DESC""").fetchall()
    except Exception as e:                                # learning is an extra: never break a turn
        log.warning("approved examples not loaded: %s", e)
        rows = []
    for r in rows:
        r["words"] = _words(r["question"])
        r["vec"] = np.asarray(r["embedding"], dtype=np.float32) if r.get("embedding") else None
        if r["vec"] is not None:
            r["vec"] /= (np.linalg.norm(r["vec"]) or 1.0)
    rev = f"{len(rows)}:{max((r['id'] for r in rows), default=0)}:{rows[0]['reviewed_at'].timestamp() if rows else 0}"
    with _lock:
        _cache.update(at=now, rows=rows, rev=rev)
    return rows


def revision() -> str:
    """Changes whenever the approved set changes: part of the router's cache key, so cached model forms are
    re-read with the new examples."""
    _approved()
    return _cache["rev"]


def route_for(text: str, had_batch: bool) -> dict | None:
    """The approved route for this exact question (wording, batch numbers aside, and follow-up context)."""
    key = shape_of(text, had_batch)
    for r in _approved():
        if r["use_route"] and r["shape"] == key:
            return {"intent": r["correct_route"], "about_previous_batch": had_batch, "example_id": r["id"]}
    return None


def route_examples(text: str, limit: int = FEW_SHOT_MAX) -> list[tuple[str, str]]:
    """The approved questions most like this one (shared words), as (question, route) pairs for the router prompt."""
    w = _words(text)
    if not w:
        return []
    scored = []
    for r in _approved():
        if r["use_route"] and r["words"]:
            j = len(w & r["words"]) / len(w | r["words"])
            if j >= FEW_SHOT_MIN_OVERLAP:
                scored.append((j, r["question"], r["correct_route"]))
    scored.sort(key=lambda x: -x[0])
    return [(q, rt) for _, q, rt in scored[:limit]]


def boost_passages(dense: list[float] | None) -> tuple[list[str], int | None]:
    """Chunk ids an approved example says answer a question this close in meaning (best match first), and that
    example's id. Chunks whose SOP has since been superseded are dropped (the caller re-checks the version)."""
    if dense is None:
        return [], None
    q = np.asarray(dense, dtype=np.float32)
    q /= (np.linalg.norm(q) or 1.0)
    best, best_sim = None, BOOST_MIN_SIMILARITY
    for r in _approved():
        if r["use_passages"] and r["vec"] is not None and r["vec"].shape == q.shape:
            sim = float(r["vec"] @ q)
            if sim >= best_sim:
                best, best_sim = r, sim
    if best is None:
        return [], None
    versions = {p["chunk_id"]: p.get("version") for p in best["passages"] or []}
    return [c for c in best["chosen_chunks"] if versions.get(c)], best["id"]


def expected_versions(example_id: int) -> dict[str, str]:
    for r in _approved():
        if r["id"] == example_id:
            return {p["chunk_id"]: p.get("version") for p in r["passages"] or []}
    return {}
