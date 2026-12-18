"""Capacity-aware scheduling, deadline fitting, event-driven recalculation and versioned timeline diffs.

Invariants checked after every (re)schedule:
  I1 a module never starts before its in-plan prerequisites have ended
  I2 no learning hours are allocated on zero-capacity days (leave, holiday, weekend)
  I3 allocated hours == module hours (unless the horizon is exhausted -> reported as unscheduled)
Completed work is frozen: allocations dated before the event's effective date are never moved."""
from __future__ import annotations

import copy
from datetime import date, timedelta

from . import config as C
from .util import iso, pdate

DEFERRABLE_TRACKS = {"work_stack_shift"}        # PoC/assignment windows are fixed -> descope nice-to-haves; others only get flagged


def eval_date(end: str, daily: dict, lag: int = C.EVAL_LAG_DAYS) -> str:
    d = pdate(end) + timedelta(days=lag)
    for _ in range(90):
        if daily.get(d.isoformat(), 0) > 0:
            return d.isoformat()
        d += timedelta(days=1)
    return d.isoformat()


def schedule_plan(plan: dict, daily: dict, effective: date | None = None) -> None:
    start = effective or pdate(plan["plan_start"])
    days = [d for d in sorted(daily) if pdate(d) >= start]
    di = 0
    left = daily[days[0]] if days else 0.0
    for m in plan["modules"]:
        if m["status"] != "scheduled":
            m["alloc"], m["start"], m["end"] = [], None, None
            m["eval"]["checkpoint_date"] = None
            continue
        kept = [a for a in m.get("alloc", []) if effective and pdate(a[0]) < effective] if effective else []
        remaining = round(m["hours"] - sum(h for _, h in kept), 4)
        new = []
        while remaining > 1e-6 and di < len(days):
            if left <= 1e-9:
                di += 1
                if di >= len(days):
                    break
                left = daily[days[di]]
                continue
            take = min(left, remaining)
            new.append([days[di], round(take, 4)])
            left = round(left - take, 4)
            remaining = round(remaining - take, 4)
        m["alloc"] = kept + new
        m["unscheduled_hours"] = round(max(0.0, remaining), 4)
        m["start"] = m["alloc"][0][0] if m["alloc"] else None
        m["end"] = m["alloc"][-1][0] if m["alloc"] else None
        old_eval = m["eval"].get("checkpoint_date")
        if m["end"]:
            if effective and old_eval and pdate(old_eval) < effective:
                pass                                           # checkpoint already happened: frozen
            else:
                m["eval"]["checkpoint_date"] = eval_date(m["end"], daily)
        else:
            m["eval"]["checkpoint_date"] = None


def finalize(plan: dict, daily: dict, target: date) -> None:
    active = [m for m in plan["modules"] if m["status"] == "scheduled" and m["end"]]
    last_end = max((pdate(m["end"]) for m in active), default=pdate(plan["plan_start"]))
    last_eval = max((pdate(m["eval"]["checkpoint_date"]) for m in active), default=last_end)
    cap = plan["capstone"]
    if cap.get("fixed_to_target"):
        cap["date"] = iso(target)
    else:
        d = last_eval + timedelta(days=1)
        while daily.get(d.isoformat(), 0) <= 0:
            d += timedelta(days=1)
        cap["date"] = iso(d)
    late_hours = sum(h for m in active for dd, h in m["alloc"] if pdate(dd) > target) + sum(m.get("unscheduled_hours", 0) for m in plan["modules"] if m["status"] == "scheduled")
    plan["risk"] = {"target_date": iso(target), "projected_end": iso(last_end), "projected_last_evaluation": iso(last_eval),
                    "slack_days": (target - last_end).days, "at_risk": last_eval > target or late_hours > 0,
                    "hours_beyond_target": round(late_hours, 2),
                    "total_scheduled_hours": round(sum(m["hours"] for m in plan["modules"] if m["status"] == "scheduled"), 2),
                    "recommended_human_action": None}
    if plan["risk"]["at_risk"]:
        plan["risk"]["recommended_human_action"] = ("escalate to manager/L&D partner: descope further, extend the window or add capacity "
                                                    "(system does not auto-decide)")


def _active_dependents(plan: dict, mid: str) -> list[str]:
    return [m["module_id"] for m in plan["modules"] if m["status"] == "scheduled" and mid in m["prereqs"]]


def fit_to_target(plan: dict, daily: dict, target: date, effective: date | None = None, allow_reinstate: bool = False) -> list[dict]:
    """Schedules; for deferrable tracks drops lowest-priority non-essential, not-started modules (leaf-first, never breaking
    prerequisites) until the plan fits the window; optionally reinstates deferred modules when there is room."""
    actions: list[dict] = []
    schedule_plan(plan, daily, effective)
    finalize(plan, daily, target)
    if plan["track"] not in DEFERRABLE_TRACKS:
        return actions
    while plan["risk"]["at_risk"]:
        cands = [m for m in plan["modules"] if m["status"] == "scheduled" and not m["essential"]
                 and not any(pdate(a[0]) < (effective or date.min) for a in m.get("alloc", []))
                 and not _active_dependents(plan, m["module_id"])]
        if not cands:
            break
        victim = sorted(cands, key=lambda m: (m["priority"], m["module_id"]))[0]
        victim["status"] = "deferred"
        victim["deferred_reason"] = f"does not fit window ending {iso(target)} (non-essential, lowest priority)"
        actions.append({"action": "deferred", "module_id": victim["module_id"]})
        orphaned = True
        while orphaned:                 # prerequisite-only modules that no longer serve any active module are descoped too
            orphaned = False
            for m in plan["modules"]:
                if (m["status"] == "scheduled" and not m["direct"] and not m["essential"] and not _active_dependents(plan, m["module_id"])
                        and not any(pdate(a[0]) < (effective or date.min) for a in m.get("alloc", []))):
                    m["status"] = "deferred"
                    m["deferred_reason"] = f"prerequisite only for deferred module(s); not needed within window ending {iso(target)}"
                    actions.append({"action": "deferred", "module_id": m["module_id"]})
                    orphaned = True
        schedule_plan(plan, daily, effective)
        finalize(plan, daily, target)
    if allow_reinstate:
        for m in sorted([x for x in plan["modules"] if x["status"] == "deferred"], key=lambda x: (-x["priority"], x["module_id"])):
            by_id = {x["module_id"]: x for x in plan["modules"]}
            if any(p in by_id and by_id[p]["status"] != "scheduled" for p in m["prereqs"]):
                continue
            m["status"] = "scheduled"
            schedule_plan(plan, daily, effective)
            finalize(plan, daily, target)
            if plan["risk"]["at_risk"]:
                m["status"] = "deferred"
                schedule_plan(plan, daily, effective)
                finalize(plan, daily, target)
            else:
                m.pop("deferred_reason", None)
                actions.append({"action": "reinstated", "module_id": m["module_id"]})
    return actions


def validate_timeline(plan: dict, daily: dict, effective: date | None = None) -> list[str]:
    v = []
    by = {m["module_id"]: m for m in plan["modules"]}
    for m in plan["modules"]:
        if m["status"] != "scheduled":
            continue
        for p in m["prereqs"]:
            if p in by and by[p]["status"] == "scheduled" and m["start"] and by[p]["end"] and pdate(m["start"]) < pdate(by[p]["end"]):
                v.append(f"I1 {m['module_id']} starts {m['start']} before prerequisite {p} ends {by[p]['end']}")
            if p in by and by[p]["status"] != "scheduled":
                v.append(f"I1 {m['module_id']} scheduled but prerequisite {p} is {by[p]['status']}")
        for d, h in m["alloc"]:
            if effective and pdate(d) < effective:
                continue            # frozen (already-completed) work is not re-judged against the new capacity
            if daily.get(d, 0) <= 0 and h > 0:
                v.append(f"I2 {m['module_id']} has {h}h on zero-capacity day {d}")
        got = round(sum(h for _, h in m["alloc"]), 3)
        if abs(got - m["hours"]) > 0.01 and not m.get("unscheduled_hours"):
            v.append(f"I3 {m['module_id']} allocated {got}h != {m['hours']}h")
    return v


def _snap(m: dict) -> dict:
    return {"status": m["status"], "start": m["start"], "end": m["end"], "evaluation": m["eval"].get("checkpoint_date")}


def _shift(a, b):
    return (pdate(b) - pdate(a)).days if a and b else None


def diff_plans(old: dict, new: dict, event_id: str | None) -> dict:
    om = {m["module_id"]: m for m in old["modules"]}
    changes, rescheduled, max_delay = [], 0, 0
    deferred_added, reinstated = [], []
    for nm in new["modules"]:
        o = om.get(nm["module_id"])
        so, sn = _snap(o), _snap(nm)
        if so == sn:
            kind = "unchanged"
        elif o["status"] == "scheduled" and nm["status"] == "deferred":
            kind = "deferred"
            deferred_added.append(nm["module_id"])
        elif o["status"] == "deferred" and nm["status"] == "scheduled":
            kind = "reinstated"
            reinstated.append(nm["module_id"])
        else:
            kind = "rescheduled"
        row = {"module_id": nm["module_id"], "title": nm["title"], "change": kind, "old": so, "new": sn,
               "start_shift_days": _shift(so["start"], sn["start"]), "end_shift_days": _shift(so["end"], sn["end"]),
               "evaluation_shift_days": _shift(so["evaluation"], sn["evaluation"])}
        if kind == "rescheduled":
            rescheduled += 1
            max_delay = max(max_delay, row["end_shift_days"] or 0)
        changes.append(row)
    return {"plan_id": new["plan_id"], "from_version": old.get("version"), "to_version": new.get("version"), "event_id": event_id,
            "modules": changes,
            "capstone": {"old": old["capstone"]["date"], "new": new["capstone"]["date"], "shift_days": _shift(old["capstone"]["date"], new["capstone"]["date"])},
            "risk": {"old": {k: old["risk"][k] for k in ("projected_end", "slack_days", "at_risk")},
                     "new": {k: new["risk"][k] for k in ("projected_end", "slack_days", "at_risk")}},
            "summary": {"modules_rescheduled": rescheduled, "max_delay_days": max_delay, "deferred": deferred_added, "reinstated": reinstated,
                        "projected_end_shift_days": _shift(old["risk"]["projected_end"], new["risk"]["projected_end"])}}


def recalculate(plan_old: dict, feats_new: dict, effective: date, event_id: str | None = None) -> tuple[dict, dict]:
    """Event-driven recalculation: freeze completed work, re-allocate the rest under the new capacity, keep prerequisite order."""
    plan = copy.deepcopy(plan_old)
    daily = feats_new["daily_capacity_hours"]
    target = pdate(feats_new["target_date"])
    actions = fit_to_target(plan, daily, target, effective=effective, allow_reinstate=True)
    plan["recalculated_as_of"] = iso(effective)
    plan["inputs"]["feature_snapshot_hash"] = feats_hash(feats_new)
    plan["actions"] = actions
    viol = validate_timeline(plan, daily, effective)
    plan["invariants"] = {"ok": not viol, "violations": viol}
    diff = diff_plans(plan_old, plan, event_id)
    diff["invariants"] = plan["invariants"]
    diff["actions"] = actions
    return plan, diff


def feats_hash(feats: dict) -> str:
    from .util import sha
    return sha(feats)[:16]
