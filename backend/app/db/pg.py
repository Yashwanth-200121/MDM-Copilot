"""Postgres access. `connect()` hands out connections from a small process-wide pool (the API calls it per request;
a fresh TCP+auth handshake costs 20-50 ms), `connect(autocommit=True)` opens a dedicated one (migrations)."""
from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path

import psycopg
from psycopg.rows import tuple_row
from psycopg_pool import ConnectionPool

from app.config import get_settings

MIGRATIONS = Path(__file__).resolve().parents[2] / "db" / "migrations"


_pool: ConnectionPool | None = None


def _reset(conn) -> None:
    conn.row_factory = tuple_row      # callers may switch a borrowed connection to dict rows; never leak that


def pool() -> ConnectionPool:
    global _pool
    if _pool is None:
        _pool = ConnectionPool(get_settings().pg_dsn, min_size=2, max_size=10, open=True, timeout=10, reset=_reset)
    return _pool


@contextmanager
def connect(autocommit: bool = False):
    if not autocommit:
        with pool().connection() as conn:     # commits on success, rolls back on exception
            yield conn
        return
    conn = psycopg.connect(get_settings().pg_dsn, autocommit=True)
    try:
        yield conn
    finally:
        conn.close()


def migrate() -> list[str]:
    applied = []
    with connect(autocommit=True) as conn:
        for f in sorted(MIGRATIONS.glob("*.sql")):
            conn.execute(f.read_text(encoding="utf-8"))
            applied.append(f.name)
    return applied


if __name__ == "__main__":
    print("applied:", ", ".join(migrate()))
