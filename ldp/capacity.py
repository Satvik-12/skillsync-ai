"""Daily/weekly learning-capacity model shared by features (offline+online) and the scheduler.

day_hours = base_weekly_hours / 5 * min(capacity_factor of overlapping signals)   (weekdays only)
- leave => factor 0;  release crunch 6h -> 1.5h/week => factor 0.25;  holidays => 0;  poc_milestone does not reduce capacity.
Capacity reductions only affect *scheduling*; they never enter fitment/gap features (fairness safeguard)."""
from __future__ import annotations

from datetime import date, timedelta

from . import config as C
from .util import is_workday, monday_of, pdate


def daily_capacity(base_hours: float, signals: list[dict], start: date | None = None, weeks: int | None = None,
                   fallback_factor: float = 1.0) -> dict[str, float]:
    start = monday_of(start or C.PLAN_START)
    weeks = weeks or C.HORIZON_WEEKS
    parsed = []
    for s in signals:
        if s["type"] == "poc_milestone":
            continue
        parsed.append((pdate(s["start"]), pdate(s["end"]), float(s["capacity_factor"])))
    out: dict[str, float] = {}
    for i in range(weeks * 7):
        d = start + timedelta(days=i)
        if not is_workday(d):
            continue
        fs = [f for a, b, f in parsed if a <= d <= b]
        factor = min(fs) if fs else 1.0
        out[d.isoformat()] = round(base_hours / 5.0 * factor * fallback_factor, 4)
    return out


def weekly(daily: dict[str, float]) -> list[tuple[str, float]]:
    wk: dict[str, float] = {}
    for k, v in daily.items():
        m = monday_of(pdate(k)).isoformat()
        wk[m] = wk.get(m, 0.0) + v
    return [(k, round(wk[k], 3)) for k in sorted(wk)]


def hours_between(daily: dict[str, float], start: date, end: date) -> float:
    return round(sum(v for k, v in daily.items() if start <= pdate(k) <= end), 3)
