"""Saved chats (Postgres `thread`, `chat_turn`). A thread belongs to the user who started it (owner = e-mail); every
read and write filters on the owner, so another user's thread looks the same as a missing one (404)."""
from __future__ import annotations

import re

from psycopg.rows import dict_row, tuple_row
from psycopg.types.json import Jsonb

from app.config import get_settings
from app.db.pg import connect

TITLE_MAX = 60


def title_from(text: str) -> str:
    t = re.sub(r"\s+", " ", text or "").strip()
    return (t if len(t) <= TITLE_MAX else t[:TITLE_MAX - 1].rsplit(" ", 1)[0] + "…") or "New chat"


def save_turn(owner: str, thread_id: str, run_id: str, messages: list[dict], state: dict, question: str,
              intent: str, turn: dict, first_token_ms: int | None, total_ms: int, meta: dict | None = None,
              message_ids: list[str] | None = None) -> dict | None:
    """Store the full transcript and this turn's usage. Returns the chat's usage totals, or None when the thread id
    belongs to someone else (nothing is written). `meta` (route, sources) and `message_ids` (this turn's answer
    messages) let a later thumbs up / down find what answered (app/learning)."""
    with connect() as conn:
        row = conn.execute("""INSERT INTO thread (thread_id, owner, title, messages, state) VALUES (%s,%s,%s,%s,%s)
                              ON CONFLICT (thread_id) DO UPDATE SET messages = EXCLUDED.messages, state = EXCLUDED.state,
                                updated_at = now(), deleted_at = NULL
                              WHERE thread.owner = EXCLUDED.owner
                              RETURNING thread_id""",
                           (thread_id, owner, title_from(question), Jsonb(messages), Jsonb(state))).fetchone()
        if row is None:
            return None
        conn.execute("""INSERT INTO chat_turn (thread_id, run_id, owner, question, intent, chat_model, prompt_tokens,
                          cached_tokens, completion_tokens, embed_tokens, model_calls, cost_usd, first_token_ms, total_ms,
                          meta, message_ids)
                        VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING""",
                     (thread_id, run_id, owner, question[:500], intent, turn.get("chat_model") or None,
                      turn["prompt_tokens"], turn["cached_tokens"], turn["completion_tokens"], turn["embed_tokens"],
                      turn["model_calls"], turn["cost_usd"], first_token_ms, total_ms, Jsonb(meta or {}),
                      list(message_ids or [])))
        return _totals(conn, thread_id)


def _totals(conn, thread_id: str) -> dict:
    r = conn.cursor(row_factory=tuple_row).execute("""SELECT count(*), coalesce(sum(prompt_tokens + completion_tokens + embed_tokens), 0),
                               coalesce(sum(cost_usd), 0) FROM chat_turn WHERE thread_id = %s""", (thread_id,)).fetchone()
    usd = float(r[2])
    return {"turns": int(r[0]), "total_tokens": int(r[1]), "cost_usd": round(usd, 8),
            "cost_inr": round(usd * get_settings().usd_inr, 4)}


def list_threads(owner: str, limit: int = 100) -> list[dict]:
    with connect() as conn:
        conn.row_factory = dict_row
        rows = conn.execute("""SELECT t.thread_id, t.title, t.created_at, t.updated_at,
                                      coalesce(sum(c.cost_usd), 0) AS cost_usd, count(c.run_id) AS turns
                               FROM thread t LEFT JOIN chat_turn c ON c.thread_id = t.thread_id
                               WHERE t.owner = %s AND t.deleted_at IS NULL
                               GROUP BY t.thread_id ORDER BY t.updated_at DESC LIMIT %s""", (owner, limit)).fetchall()
    rate = get_settings().usd_inr
    return [{"thread_id": r["thread_id"], "title": r["title"], "created_at": r["created_at"].isoformat(),
             "updated_at": r["updated_at"].isoformat(), "turns": r["turns"],
             "cost_inr": round(float(r["cost_usd"]) * rate, 4)} for r in rows]


def get_thread(owner: str, thread_id: str) -> dict | None:
    with connect() as conn:
        conn.row_factory = dict_row
        r = conn.execute("""SELECT thread_id, title, messages, state, created_at, updated_at FROM thread
                            WHERE thread_id = %s AND owner = %s AND deleted_at IS NULL""", (thread_id, owner)).fetchone()
        if r is None:
            return None
        last = conn.execute("""SELECT chat_model, prompt_tokens, cached_tokens, completion_tokens, embed_tokens,
                                      model_calls, cost_usd, first_token_ms, total_ms FROM chat_turn WHERE thread_id = %s
                               ORDER BY created_at DESC LIMIT 1""", (thread_id,)).fetchone()
        totals = _totals(conn, thread_id)
    rate = get_settings().usd_inr
    turn = None
    if last:
        turn = {**{k: last[k] for k in ("chat_model", "prompt_tokens", "cached_tokens", "completion_tokens",
                                         "embed_tokens", "model_calls", "first_token_ms", "total_ms")},
                "cost_usd": float(last["cost_usd"]), "cost_inr": round(float(last["cost_usd"]) * rate, 4),
                "total_tokens": last["prompt_tokens"] + last["completion_tokens"] + last["embed_tokens"]}
    return {"thread_id": r["thread_id"], "title": r["title"], "messages": r["messages"], "state": r["state"],
            "created_at": r["created_at"].isoformat(), "updated_at": r["updated_at"].isoformat(),
            "usage": {"turn": turn, "session": totals}}


def rename(owner: str, thread_id: str, title: str) -> bool:
    with connect() as conn:
        return conn.execute("UPDATE thread SET title = %s WHERE thread_id = %s AND owner = %s AND deleted_at IS NULL",
                            (title_from(title), thread_id, owner)).rowcount > 0


def delete(owner: str, thread_id: str) -> bool:
    """Soft delete: the chat disappears from the sidebar; its usage rows stay for cost reporting."""
    with connect() as conn:
        return conn.execute("UPDATE thread SET deleted_at = now() WHERE thread_id = %s AND owner = %s "
                            "AND deleted_at IS NULL", (thread_id, owner)).rowcount > 0


def feedback(owner: str, thread_id: str, message_id: str, value: str, comment: str | None = None) -> bool:
    """Thumbs up / down on one answer (ARCHITECTURE.md: feedback table). Only on the caller's own chat; a new vote
    on the same answer replaces the old one."""
    with connect() as conn:
        if conn.execute("SELECT 1 FROM thread WHERE thread_id = %s AND owner = %s AND deleted_at IS NULL",
                        (thread_id, owner)).fetchone() is None:
            return False
        conn.execute("DELETE FROM feedback WHERE thread_id = %s AND message_id = %s", (thread_id, message_id))
        conn.execute("INSERT INTO feedback (thread_id, message_id, value, comment, created_at) VALUES (%s, %s, %s, %s, now())",
                     (thread_id, message_id, value, comment))
        return True
