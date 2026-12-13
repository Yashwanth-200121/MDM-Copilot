"""Demo clock. The mock data was generated "as of" a fixed instant; the seeder shifted it by whole weeks. The app's
"now" is that shifted instant plus the real time elapsed since seeding, so pending ages in the demo look exactly as
the generator wrote them (e.g. "pending 8 working days") instead of growing with the gap between seeding and today."""
from __future__ import annotations

import json
from datetime import date, datetime, timedelta, timezone
from functools import lru_cache

from app.config import REPO_ROOT

IST = timezone(timedelta(hours=5, minutes=30))


@lru_cache
def _anchor() -> tuple[datetime, datetime, int] | None:
    from app.db.pg import connect
    try:
        with connect() as conn:
            row = conn.execute("SELECT value FROM app_meta WHERE key='mock_seed'").fetchone()
    except Exception:
        return None
    if not row:
        return None
    v = row[0]
    return datetime.fromisoformat(v["as_of_effective"]), datetime.fromisoformat(v["seeded_at"]), int(v["shift_days"])


def now() -> datetime:
    a = _anchor()
    real = datetime.now(IST)
    return real if a is None else (a[0] + (real - a[1])).astimezone(IST)


@lru_cache
def holidays() -> set[date]:
    meta = json.loads((REPO_ROOT / "data" / "mock" / "meta.json").read_text(encoding="utf-8"))
    shift = _anchor()[2] if _anchor() else 0
    return {date.fromisoformat(d) + timedelta(days=shift) for d in meta.get("holidays", [])}


def is_workday(d: date) -> bool:
    return d.weekday() < 5 and d not in holidays()


def working_days_between(a: datetime, b: datetime) -> int:
    """Working days strictly after a's date up to and including b's date (same rule as the mock generator)."""
    n, d = 0, a.astimezone(IST).date()
    end = b.astimezone(IST).date()
    while d < end:
        d += timedelta(days=1)
        if is_workday(d):
            n += 1
    return n
