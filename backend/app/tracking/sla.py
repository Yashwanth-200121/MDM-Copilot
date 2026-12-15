"""SLA clocks for a batch (SOP-MDM-011 §6.3, Table 6-2). Two clocks, both counted in working hours (09:30-18:30 IST,
Monday-Friday, company holidays skipped):

* step clock: the step a batch is waiting at. It starts when the batch enters the step. After a send-back the step
  starts again from zero when the requester resubmits (the step's new history row has a new entered_at).
* overall clock: submission to batch close. Time with the requester after a send-back does not count.

Urgent batches (priority "high") get half the time. A clock is "at risk" once 75% of its time is used.
Targets are assumptions until the MDM team shares the real ones (docs/DECISIONS.md)."""
from __future__ import annotations

from datetime import datetime, time, timedelta

from app import clock

DAY_START, DAY_END = time(9, 30), time(18, 30)
HOURS_PER_DAY = 9.0
STEP_TARGET_H = {"hod": 8, "procurement_head": 16, "finance": 16, "validator": 8, "uploader": 8}
OVERALL_TARGET_H = 63            # 7 working days
URGENT_FACTOR = 0.5
AT_RISK = 0.75
OPEN = ("in_approval", "sent_back")
LABEL = {"on_track": "On track", "at_risk": "About to breach", "breached": "SLA breached", "met": "Within SLA",
         "missed": "SLA missed", "paused": "Paused (with requester)"}


def working_hours_between(a: datetime | None, b: datetime | None) -> float:
    """Working hours in [a, b]."""
    if not a or not b or b <= a:
        return 0.0
    a, b = a.astimezone(clock.IST), b.astimezone(clock.IST)
    total, d = 0.0, a.date()
    while d <= b.date():
        if clock.is_workday(d):
            lo = max(a, datetime.combine(d, DAY_START, clock.IST))
            hi = min(b, datetime.combine(d, DAY_END, clock.IST))
            if hi > lo:
                total += (hi - lo).total_seconds() / 3600
        d += timedelta(days=1)
    return total


def target_hours(step_role: str | None, priority: str | None) -> float | None:
    base = OVERALL_TARGET_H if step_role is None else STEP_TARGET_H.get(step_role)
    if base is None:
        return None
    return base * (URGENT_FACTOR if priority == "high" else 1)


def fmt_hours(h: float) -> str:
    """Under two working days in hours ('16 h'); longer as working days of 9 h ('3 wd 2 h')."""
    if 0 < h < 0.25:
        return "< 0.5 h"
    h = round(h * 2) / 2
    if h < 2 * HOURS_PER_DAY:
        return f"{int(h) if h == int(h) else h} h"
    d, rest = divmod(h, HOURS_PER_DAY)
    rest = int(rest) if rest == int(rest) else rest
    if d and rest:
        return f"{int(d)} wd {rest} h"
    return f"{int(d)} wd" if d else f"{rest} h"


def _clock(used: float, target: float, running: bool, paused: bool = False) -> dict:
    ratio = used / target if target else 0
    if paused:
        status = "paused"
    elif running:
        status = "breached" if ratio >= 1 else "at_risk" if ratio >= AT_RISK else "on_track"
    else:
        status = "missed" if ratio > 1 else "met"
    out = {"status": status, "label": LABEL[status], "used_h": round(used, 1), "target_h": target,
           "pct": round(100 * ratio)}
    if running and not paused:
        left = target - used
        out["left_h" if left >= 0 else "over_h"] = round(abs(left), 1)
        out["text"] = f"{fmt_hours(left)} left" if left >= 0 else f"{fmt_hours(-left)} over"
    else:
        out["text"] = f"{fmt_hours(used)} of {fmt_hours(target)}"
    return out


def _end(cr: dict, steps: list[dict], now: datetime) -> datetime:
    if cr["status"] in OPEN:
        return now
    if cr.get("closed_at"):
        return cr["closed_at"]
    acted = [s["acted_at"] for s in steps if s.get("acted_at")]
    return max(acted) if acted else now


def overall(cr: dict, steps: list[dict], now: datetime) -> dict | None:
    """Overall clock; None for drafts and batches never submitted."""
    if not cr.get("submitted_at") or cr["status"] in ("draft", "submitted"):
        return None
    end = _end(cr, steps, now)
    used = working_hours_between(cr["submitted_at"], end)
    for s in steps:                                  # time with the requester after a send-back is excluded
        if s["step_no"] == 0 and s["seq"] > 0:
            used -= working_hours_between(s["entered_at"], min(s["acted_at"] or end, end))
    running = cr["status"] in OPEN
    out = _clock(max(used, 0.0), target_hours(None, cr.get("priority")), running, paused=cr["status"] == "sent_back")
    if not running and cr["status"] != "closed":     # rejected / withdrawn: show the time used, no verdict
        out.update(status="stopped", label="Stopped", text=f"{fmt_hours(max(used, 0.0))} used")
    return out


def step_clock(step: dict, priority: str | None, now: datetime) -> dict | None:
    target = target_hours(step["step_role"], priority)
    if target is None or not step.get("entered_at"):
        return None
    if step["state"] == "pending":
        return _clock(working_hours_between(step["entered_at"], now), target, running=True)
    if step["state"] in ("approved", "sent_back", "rejected") and step.get("acted_at"):
        return _clock(working_hours_between(step["entered_at"], step["acted_at"]), target, running=False)
    return None


def batch_sla(cr: dict, steps: list[dict], now: datetime | None = None) -> dict | None:
    """{'step': clock of the current step | None, 'overall': overall clock, 'status': the worse of the two, 'urgent'}"""
    now = now or clock.now()
    ov = overall(cr, steps, now)
    if ov is None:
        return None
    cur = None
    if cr["status"] == "in_approval":
        pending = [s for s in steps if s["state"] == "pending"]
        if pending:
            cur = step_clock(pending[-1], cr.get("priority"), now)
            if cur:
                cur["step_role"] = pending[-1]["step_role"]
    rank = ["breached", "at_risk", "on_track", "paused", "missed", "met", "stopped"]
    worst = min([c["status"] for c in (cur, ov) if c], key=rank.index)
    return {"step": cur, "overall": ov, "status": worst, "label": LABEL.get(worst, worst.title()),
            "urgent": cr.get("priority") == "high"}
