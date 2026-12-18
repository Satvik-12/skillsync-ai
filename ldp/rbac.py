"""Role-based, field-level access control (DPDP purpose-limitation / need-to-know) with an access log.

Levels: full | summary | none.  Every call is recorded in OLTP.access_log (who, what, decision, fields released)."""
from __future__ import annotations

from . import storage as S
from .util import jdump, utcnow

FIELDS = ["resume_text", "interview", "week1_notes", "appraisals", "feedback_360", "projects", "assignment"]

MATRIX = {
    "employee":        dict(resume_text="full", interview="none", week1_notes="full", appraisals="full", feedback_360="summary", projects="full", assignment="full"),
    "manager":         dict(resume_text="summary", interview="full", week1_notes="full", appraisals="full", feedback_360="summary", projects="full", assignment="full"),
    "poc_manager":     dict(resume_text="none", interview="none", week1_notes="none", appraisals="none", feedback_360="none", projects="summary", assignment="full"),
    "ld_partner":      dict(resume_text="summary", interview="summary", week1_notes="summary", appraisals="summary", feedback_360="none", projects="summary", assignment="full"),
    "promo_committee": dict(resume_text="none", interview="none", week1_notes="none", appraisals="full", feedback_360="full", projects="full", assignment="none"),
    "sme_assessor":    dict(resume_text="none", interview="none", week1_notes="none", appraisals="none", feedback_360="none", projects="none", assignment="none"),
    "privacy_officer": dict(resume_text="none", interview="none", week1_notes="none", appraisals="none", feedback_360="none", projects="none", assignment="none"),
}
NEEDS_RELATION = {"manager", "poc_manager", "employee"}
TRACK_LIMITS = {"promo_committee": {"promotion"}}


def _summary(field: str, v):
    if field == "resume_text":
        return (v or "").split("\n")[0][:80] + " …[summary]"
    if field == "interview":
        return {"verdict": v.get("verdict"), "gap_skills": [(g["skill"], g.get("severity")) for g in v.get("gaps", [])], "notes": "[withheld]"}
    if field == "week1_notes":
        return {"date": v.get("date"), "text": "[withheld: see unsaid-expectation skills in plan]"}
    if field == "appraisals":
        return [{"date": a["date"], "rating": a["rating"], "text": "[withheld]"} for a in v]
    if field == "feedback_360":
        sc = [x["score"] for x in v]
        return {"count": len(sc), "mean_score": round(sum(sc) / len(sc), 2) if sc else None, "raters": "[anonymised]", "text": "[withheld]"}
    if field == "projects":
        return [{"name": p["name"]} for p in v]
    return v


def _related(ctx, role: str, requester: str, subject: str) -> bool:
    if role not in NEEDS_RELATION:
        return True
    if role == "employee":
        return requester == subject
    hr = ctx.hrms[subject]
    prof = ctx.profile(subject)
    return requester == hr["manager_id"] or requester == (prof.get("assignment") or {}).get("manager_id")


def _log(requester, role, entity, subject, decision, detail):
    with S.oltp() as c:
        c.execute("INSERT INTO access_log(ts, requester_id, role, entity, subject_id, decision, detail_json) VALUES(?,?,?,?,?,?,?)",
                  (utcnow(), requester, role, entity, subject, decision, jdump(detail)))


def view_profile(ctx, subject: str, role: str, requester: str) -> dict:
    prof = ctx.profile(subject)
    if role not in MATRIX or not _related(ctx, role, requester, subject) or prof["track"] not in TRACK_LIMITS.get(role, {prof["track"]}):
        _log(requester, role, "profile", subject, "DENY", {})
        return {"_access": "DENIED"}
    out, rel = {"employee_id": subject, "track": prof["track"], "_role": role}, {}
    for f in FIELDS:
        lvl = MATRIX[role][f]
        rel[f] = lvl
        if lvl == "none" or f not in prof:
            continue
        out[f] = prof[f] if lvl == "full" else _summary(f, prof[f])
    if role == "privacy_officer":
        out["_quality"] = prof.get("_quality")
    _log(requester, role, "profile", subject, "ALLOW" if all(v == "full" for v in rel.values() if v != "none") else "PARTIAL", rel)
    return out


def view_schedule(ctx, subject: str, role: str, requester: str, signals: list[dict]) -> dict:
    if not _related(ctx, role, requester, subject) and role in NEEDS_RELATION:
        _log(requester, role, "schedule", subject, "DENY", {})
        return {"_access": "DENIED"}
    if role == "employee":
        out = {"signals": signals}
    elif role in ("manager", "poc_manager"):
        out = {"availability": [{"start": s["start"], "end": s["end"], "available_fraction": s["capacity_factor"]} for s in signals
                                if s["type"] != "holiday"], "note": "event titles/types withheld (calendar privacy)"}
    elif role == "ld_partner":
        out = {"note": "aggregate weekly learning hours only (see plan.summary.avg_weekly_hours)"}
    else:
        _log(requester, role, "schedule", subject, "DENY", {})
        return {"_access": "DENIED"}
    _log(requester, role, "schedule", subject, "PARTIAL" if role != "employee" else "ALLOW", {"role": role})
    return out


def view_plan(ctx, plan: dict, role: str, requester: str) -> dict:
    emp = plan["employee_id"]
    if role in ("employee", "manager", "poc_manager") and not _related(ctx, role, requester, emp):
        _log(requester, role, "plan", emp, "DENY", {})
        return {"_access": "DENIED"}
    if role in ("employee", "manager", "poc_manager", "ld_partner"):
        _log(requester, role, "plan", emp, "ALLOW", {})
        return plan
    if role == "sme_assessor":
        mine = [{"module_id": m["module_id"], "title": m["title"], "eval": m["eval"]} for m in plan["modules"]
                if m["eval"]["reviewer"]["id"] == requester and m["status"] == "scheduled"]
        _log(requester, role, "plan", emp, "PARTIAL", {"modules": len(mine)})
        return {"plan_id": plan["plan_id"], "assigned_evaluations": mine}
    if role == "promo_committee" and plan["track"] == "promotion":
        _log(requester, role, "plan", emp, "PARTIAL", {})
        return {"plan_id": plan["plan_id"], "capstone": plan["capstone"], "risk": plan["risk"], "summary": plan["summary"],
                "decision_authority": plan["decision_authority"]}
    _log(requester, role, "plan", emp, "DENY", {})
    return {"_access": "DENIED"}
