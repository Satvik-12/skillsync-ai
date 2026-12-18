"""Event-driven schedule recalculation.

Producers drop JSON events into data/events/inbox (HRMS leave approvals, release calendar, PoC owners...).
The listener validates -> persists the signal (OLTP) -> re-materialises features at the event date -> recalculates the plan
-> stores a new plan version + versioned timeline diff -> archives the event. Idempotent on event_id."""
from __future__ import annotations

import json
import shutil
import time
from datetime import date

from . import config as C
from . import feature_store as FS
from . import planstore as PS
from . import scheduler as SCH
from . import storage as S
from .context import Context
from .quality import F
from .util import audit, jdump, pdate, utcnow, write_json

CAPACITY_TYPES = {"capacity_override", "leave", "release_crunch", "shift_change"}
EVENT_TYPES = CAPACITY_TYPES | {"poc_deadline_shift"}


def preset(name: str) -> dict:
    """Demo disruptions for the three journeys."""
    P = {
        "crunch": dict(type="release_crunch", employee_id="E-1001", start="2026-02-02", end="2026-02-13", hours_per_week=1.5,
                       received_at="2026-01-28", source="release_calendar", note="Two-week release crunch: 6 h/week -> 1.5 h/week"),
        "leave": dict(type="leave", employee_id="E-2001", start="2026-02-09", end="2026-02-20", received_at="2026-01-30",
                      source="hrms_leave", note="Approved two-week leave"),
        "deadline": dict(type="poc_deadline_shift", employee_id="E-3001", new_deadline="2026-02-20", received_at="2026-01-28",
                         source="poc_owner", note="Sponsor pulled the PoC demo forward by a week"),
        "poc_crunch": dict(type="capacity_override", employee_id="E-3001", start="2026-02-02", end="2026-02-13", hours_per_week=1.5,
                           received_at="2026-01-30", source="delivery_manager", note="Production incident backlog: 6 h/week -> 1.5 h/week"),
    }
    ev = dict(P[name])
    ev["event_id"] = f"EVT-{ev['employee_id']}-{ev['type']}-{ev['received_at']}"
    return ev


def emit(ev: dict) -> str:
    inbox = C.EVENTS / "inbox"
    inbox.mkdir(parents=True, exist_ok=True)
    p = inbox / f"{ev['event_id']}.json"
    p.write_text(json.dumps(ev, indent=2), encoding="utf-8")
    audit("events", "event_emitted", event=ev["event_id"], type=ev.get("type"), employee=ev.get("employee_id"))
    return str(p)


def validate_event(ev: dict, ctx: Context) -> list[dict]:
    f = []
    if not ev.get("event_id"):
        f.append(F("MISSING_EVENT_ID", "ERROR", "event_id required (idempotency key)", "event_id"))
    if ev.get("type") not in EVENT_TYPES:
        f.append(F("UNKNOWN_EVENT_TYPE", "ERROR", f"type {ev.get('type')!r}", "type"))
    emp = ev.get("employee_id")
    if emp not in ctx.hrms:
        f.append(F("UNKNOWN_EMPLOYEE", "ERROR", f"{emp}", "employee_id"))
    elif not PS.current_version(f"PLAN-{emp}"):
        f.append(F("NO_ACTIVE_PLAN", "ERROR", f"no plan exists for {emp} (record quarantined or not yet generated)", "employee_id"))
    try:
        rec = pdate(ev["received_at"])
        if rec < C.AS_OF:
            f.append(F("STALE_EVENT", "ERROR", "received_at before pipeline as_of", "received_at"))
    except Exception:
        f.append(F("BAD_DATE", "ERROR", "received_at missing/invalid", "received_at"))
    if ev.get("type") in CAPACITY_TYPES:
        try:
            s, e = pdate(ev["start"]), pdate(ev["end"])
            if e < s:
                f.append(F("INVALID_DATE_RANGE", "ERROR", "end before start", "end"))
        except Exception:
            f.append(F("BAD_DATE", "ERROR", "start/end missing or invalid", "start"))
        if ev["type"] == "leave":
            pass
        elif ev.get("capacity_factor") is None and ev.get("hours_per_week") is None:
            f.append(F("MISSING_CAPACITY", "ERROR", "need capacity_factor or hours_per_week", "capacity_factor"))
    if ev.get("type") == "poc_deadline_shift":
        try:
            pdate(ev["new_deadline"])
        except Exception:
            f.append(F("BAD_DATE", "ERROR", "new_deadline missing/invalid", "new_deadline"))
        if emp in ctx.hrms and PS.current_version(f"PLAN-{emp}"):
            plan = PS.load_plan(f"PLAN-{emp}")
            if plan["track"] != "work_stack_shift":
                f.append(F("TRACK_MISMATCH", "ERROR", "deadline shift only applies to assignment/PoC plans", "type"))
    return f


def handle_event(ev: dict) -> dict:
    t0 = time.perf_counter()
    ctx = Context()
    eid = ev.get("event_id", "UNKNOWN")
    with S.oltp() as c:
        done = c.execute("SELECT status FROM processed_events WHERE event_id=?", (eid,)).fetchone()
    if done:
        audit("events", "duplicate_ignored", "WARN", event=eid)
        return {"event_id": eid, "status": "DUPLICATE_IGNORED"}
    findings = validate_event(ev, ctx)
    if any(x["severity"] == "ERROR" for x in findings):
        res = {"event_id": eid, "status": "REJECTED", "reasons": [x["code"] for x in findings]}
        with S.oltp() as c:
            c.execute("INSERT OR REPLACE INTO processed_events VALUES(?,?,?,?)", (eid, "REJECTED", jdump(res), utcnow()))
        audit("events", "event_rejected", "WARN", event=eid, reasons=res["reasons"])
        return res

    emp = ev["employee_id"]
    plan_id = f"PLAN-{emp}"
    old = PS.load_plan(plan_id)
    # Effective date = event knowledge date, but never earlier than the plan's last recalculation: a late-arriving event must not
    # "forget" newer signals (point-in-time features at an earlier as_of would drop them). Signal keeps its own created_at.
    effective = max(pdate(ev["received_at"]), pdate(old.get("recalculated_as_of") or old["as_of"]))
    base = ctx.hrms[emp]["base_learning_hours"]
    payload = dict(ev)
    if ev["type"] in CAPACITY_TYPES:
        payload["capacity_factor"] = 0.0 if ev["type"] == "leave" else (
            float(ev["capacity_factor"]) if ev.get("capacity_factor") is not None else round(float(ev["hours_per_week"]) / base, 4))
    with S.oltp() as c:
        if ev["type"] in CAPACITY_TYPES:
            c.execute("INSERT INTO schedule_events VALUES(?,?,?,?,?,?)", (eid, emp, ev["type"], jdump(payload), pdate(ev["received_at"]).isoformat(), utcnow()))
        else:
            c.execute("INSERT INTO assignment_overrides(employee_id, deadline, created_at, event_id) VALUES(?,?,?,?)",
                      (emp, pdate(ev["new_deadline"]).isoformat(), pdate(ev["received_at"]).isoformat(), eid))
    ctx = Context()                                       # re-read dynamic signals
    feats = FS.serve(ctx, emp, effective)                 # same code path as offline; online store write-through
    new, diff = SCH.recalculate(old, feats, effective, eid)
    ver = PS.save_plan(new, f"event {eid}: {ev['type']}", event_id=eid)
    diff["from_version"], diff["to_version"] = old["version"], ver
    latency = round((time.perf_counter() - t0) * 1000, 1)
    PS.save_diff(diff, latency)
    res = {"event_id": eid, "status": "APPLIED", "plan_id": plan_id, "from_version": old["version"], "to_version": ver,
           "latency_ms": latency, "summary": diff["summary"], "invariants_ok": diff["invariants"]["ok"]}
    with S.oltp() as c:
        c.execute("INSERT OR REPLACE INTO processed_events VALUES(?,?,?,?)", (eid, "APPLIED", jdump(res), utcnow()))
    audit("events", "plan_recalculated", event=eid, plan=plan_id, from_version=old["version"], to_version=ver, latency_ms=latency,
          rescheduled=diff["summary"]["modules_rescheduled"], max_delay_days=diff["summary"]["max_delay_days"], invariants_ok=diff["invariants"]["ok"])
    return res


def process_inbox(once: bool = True, poll: float = 0.5, max_idle: float | None = None) -> list[dict]:
    inbox, done, rej = C.EVENTS / "inbox", C.EVENTS / "processed", C.EVENTS / "rejected"
    for d in (inbox, done, rej):
        d.mkdir(parents=True, exist_ok=True)
    results, idle = [], 0.0
    while True:
        def _key(p):                                   # process in event-time order, then id (deterministic)
            try:
                return (json.loads(p.read_text(encoding="utf-8")).get("received_at", ""), p.name)
            except Exception:
                return ("", p.name)
        files = sorted(inbox.glob("*.json"), key=_key)
        for f in files:
            try:
                ev = json.loads(f.read_text(encoding="utf-8"))
                res = handle_event(ev)
            except Exception as e:                       # malformed file / unexpected failure must not kill the listener
                res = {"event_id": f.stem, "status": "ERROR", "error": str(e)}
                audit("events", "event_error", "ERROR", file=f.name, error=str(e))
            write_json((done if res["status"] in ("APPLIED", "DUPLICATE_IGNORED") else rej) / f"{f.stem}.result.json", res)
            shutil.move(str(f), str((done if res["status"] in ("APPLIED", "DUPLICATE_IGNORED") else rej) / f.name))
            results.append(res)
        if once:
            return results
        idle = 0.0 if files else idle + poll
        if max_idle is not None and idle >= max_idle:
            return results
        time.sleep(poll)
