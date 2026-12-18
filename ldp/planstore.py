"""Operational (OLTP) persistence for plans: versions, timeline diffs, human approvals, rollback."""
from __future__ import annotations

import json

from . import storage as S
from .planner import content_hash
from .util import audit, jdump, utcnow

HUMAN_ROLES = {"manager", "poc_manager", "ld_partner", "promo_committee"}


def save_plan(plan: dict, reason: str, event_id: str | None = None, status: str | None = None) -> int:
    with S.oltp() as c:
        r = c.execute("SELECT current_version FROM plans WHERE plan_id=?", (plan["plan_id"],)).fetchone()
        ver = (r["current_version"] + 1) if r else 1
        plan["version"] = ver
        plan["status"] = status or ("DRAFT_PENDING_HUMAN_APPROVAL" if ver == 1 else "REVISED_PENDING_ACK")
        h = content_hash(plan)
        c.execute("INSERT INTO plan_versions VALUES(?,?,?,?,?,?,?)", (plan["plan_id"], ver, jdump(plan), h, reason, event_id, utcnow()))
        c.execute("INSERT OR REPLACE INTO plans VALUES(?,?,?,?,?,?)", (plan["plan_id"], plan["employee_id"], plan["track"], ver, plan["status"], utcnow()))
    with S.olap() as c:
        c.execute("DELETE FROM fact_plan_module WHERE plan_id=? AND version=?", (plan["plan_id"], ver))
        c.executemany("INSERT INTO fact_plan_module VALUES(?,?,?,?,?,?,?,?,?)",
                      [(plan["plan_id"], ver, m["module_id"], m["order"], m["hours"], m["start"], m["end"], m["eval"]["checkpoint_date"], m["status"]) for m in plan["modules"]])
    audit("plan", "plan_saved", plan=plan["plan_id"], version=ver, reason=reason, content_hash=h, event=event_id)
    return ver


def load_plan(plan_id: str, version: int | None = None) -> dict | None:
    with S.oltp() as c:
        if version is None:
            r = c.execute("SELECT current_version FROM plans WHERE plan_id=?", (plan_id,)).fetchone()
            if not r:
                return None
            version = r["current_version"]
        r = c.execute("SELECT content_json FROM plan_versions WHERE plan_id=? AND version=?", (plan_id, version)).fetchone()
        st = c.execute("SELECT status FROM plans WHERE plan_id=?", (plan_id,)).fetchone()
    if not r:
        return None
    plan = json.loads(r["content_json"])
    if version == current_version(plan_id) and st:
        plan["status"] = st["status"]
    return plan


def current_version(plan_id: str) -> int | None:
    with S.oltp() as c:
        r = c.execute("SELECT current_version FROM plans WHERE plan_id=?", (plan_id,)).fetchone()
    return r["current_version"] if r else None


def list_versions(plan_id: str) -> list[dict]:
    with S.oltp() as c:
        return [dict(r) for r in c.execute("SELECT version, content_hash, reason, event_id, created_at FROM plan_versions WHERE plan_id=? ORDER BY version", (plan_id,))]


def list_plans() -> list[dict]:
    with S.oltp() as c:
        return [dict(r) for r in c.execute("SELECT * FROM plans ORDER BY plan_id")]


def save_diff(diff: dict, latency_ms: float) -> None:
    with S.oltp() as c:
        c.execute("INSERT INTO timeline_diffs(plan_id, from_version, to_version, event_id, diff_json, latency_ms, created_at) VALUES(?,?,?,?,?,?,?)",
                  (diff["plan_id"], diff["from_version"], diff["to_version"], diff["event_id"], jdump(diff), latency_ms, utcnow()))
    with S.olap() as c:
        c.execute("INSERT INTO fact_timeline_diff VALUES(?,?,?,?,?,?,?,?)",
                  (diff["plan_id"], diff["from_version"], diff["to_version"], diff["event_id"], diff["summary"]["max_delay_days"],
                   diff["summary"]["modules_rescheduled"], latency_ms, utcnow()))


def list_diffs(plan_id: str | None = None) -> list[dict]:
    with S.oltp() as c:
        q = "SELECT * FROM timeline_diffs" + (" WHERE plan_id=?" if plan_id else "") + " ORDER BY diff_id"
        rows = c.execute(q, (plan_id,) if plan_id else ()).fetchall()
    return [{**dict(r), "diff": json.loads(r["diff_json"])} for r in rows]


def approve(plan_id: str, approver_id: str, approver_role: str, decision: str = "APPROVE", comment: str = "") -> dict:
    """Human-in-the-loop gate. Only human roles may approve; service/AI identities are rejected."""
    if approver_role not in HUMAN_ROLES or approver_id.upper().startswith(("SYS", "AI", "BOT")):
        raise PermissionError(f"{approver_id} ({approver_role}) is not an authorised human approver")
    ver = current_version(plan_id)
    if ver is None:
        raise KeyError(plan_id)
    with S.oltp() as c:
        c.execute("INSERT INTO approvals(plan_id, version, approver_id, approver_role, decision, comment, created_at) VALUES(?,?,?,?,?,?,?)",
                  (plan_id, ver, approver_id, approver_role, decision, comment, utcnow()))
        status = "APPROVED_BY_HUMAN" if decision == "APPROVE" else "CHANGES_REQUESTED"
        c.execute("UPDATE plans SET status=?, updated_at=? WHERE plan_id=?", (status, utcnow(), plan_id))
    audit("plan", "human_decision", plan=plan_id, version=ver, approver=approver_id, role=approver_role, decision=decision)
    return {"plan_id": plan_id, "version": ver, "status": status, "approver": approver_id}


def rollback(plan_id: str, to_version: int, by: str, role: str = "ld_partner") -> int:
    if role not in HUMAN_ROLES:
        raise PermissionError("rollback requires a human approver role")
    old = load_plan(plan_id, to_version)
    if not old:
        raise KeyError(f"{plan_id} v{to_version}")
    ver = save_plan(old, f"rollback to v{to_version} by {by}", status="ROLLED_BACK_PENDING_ACK")
    audit("plan", "rollback", "WARN", plan=plan_id, to_version=to_version, new_version=ver, by=by)
    return ver
