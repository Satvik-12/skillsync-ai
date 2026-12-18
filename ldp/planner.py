"""Customised plan + evaluation-rubric generation (pure function of Context + feature values).

AI RECOMMENDS AND DRAFTS; HUMANS APPROVE. Every plan is created as DRAFT_PENDING_HUMAN_APPROVAL, every evaluation names a human
reviewer and requires sign-off, and no output ever contains a promotion / probation decision."""
from __future__ import annotations

from datetime import date

from . import config as C
from . import curriculum as CUR
from . import scheduler as SCH
from .util import iso, pdate, sha

CAPSTONES = {
    "onboarding": dict(type="readiness_review", template="RB-READINESS", fixed=False,
                       task="Review delivered modules and coverage of Week-1 unsaid expectations with the hiring manager"),
    "promotion": dict(type="promotion_capstone", template="RB-CAPSTONE-PROMO", fixed=False,
                      task="Lead a cross-team design and present evidence against the target competency matrix"),
    "work_stack_shift": dict(type="poc_demo", template="RB-DEMO", fixed=True, task="Live demo to the business sponsor on the fixed demo date"),
}
RESOURCE_TYPES = ("guide", "kt", "meeting_notes")


def _reviewer(ctx, role: str, domain: str, prof: dict, hr: dict) -> dict:
    if role == "sme":
        pid = ctx.directory["sme_by_domain"].get(domain) or "L-101"
    elif role == "manager":
        pid = hr["manager_id"]
    elif role == "poc_manager":
        pid = (prof.get("assignment") or {}).get("manager_id") or hr["manager_id"]
    elif role == "promo_committee":
        pid = "PC-01"
    else:
        pid = "L-101"
    p = ctx.person(pid)
    return {"id": p["id"], "name": p["name"], "role": p["role"]}


def _resource(ctx, emp: str, skill: str) -> dict | None:
    desc = ctx.lex.skills[skill]["description"]
    for h in ctx.vs.search(f"{skill} {desc}", k=8):
        m = h["meta"]
        if m.get("doc_type") in RESOURCE_TYPES and h["score"] >= 0.1 and (not m.get("employees") or emp in m["employees"]):
            return {"doc_id": h["doc_id"], "doc": m.get("doc"), "score": h["score"], "type": m["doc_type"]}
    return None


def generate_plan(ctx, emp: str, feats: dict, as_of: date, registry_version: str) -> dict:
    prof, hr = ctx.profile(emp), ctx.hrms[emp]
    track = prof["track"]
    gaps = feats["skill_gaps"]
    seq = feats["module_sequence"]
    in_plan = {s["module_id"] for s in seq}
    dependents: dict[str, list[str]] = {}
    for s in seq:
        for p in ctx.modules[s["module_id"]]["prereqs"]:
            if p in in_plan:
                dependents.setdefault(p, []).append(s["module_id"])

    modules = []
    for i, s in enumerate(seq, 1):
        m = ctx.modules[s["module_id"]]
        skill = ctx.lex.skills[m["skill"]]
        rub = ctx.rubrics[(m["rubric_template"], m["rubric_version"])]
        if s["direct"]:
            g = gaps[m["skill"]]
            why = f"{m['skill']} {g['current']}→{g['target']} (weight {g['weight']}"
            why += f"; flagged {g['flag']}" if g["flag"] else ""
            why += "; UNSAID expectation not in JD" if g["unsaid"] else ""
            why += "; must-have" if track == "work_stack_shift" and g["essential"] else ""
            why += ")"
        else:
            why = f"Prerequisite for {', '.join(sorted(dependents.get(m['module_id'], [])))}"
        ev = {"template_id": rub["template_id"], "rubric_version": rub["version"], "task": rub["task_template"].format(task=f"{skill['task_hint']} (level {m['to_level']})"),
              "criteria": rub["criteria"], "pass_threshold": rub["pass_threshold"],
              "reviewer": _reviewer(ctx, rub["reviewer_role"], m["domain"], prof, hr), "signoff": "HUMAN_REQUIRED", "status": "PENDING",
              "checkpoint_date": None}
        if m.get("rubric_version_pinned"):
            ev["rubric_repinned_from"] = m["rubric_version_pinned"]
        modules.append({"order": i, "module_id": m["module_id"], "title": m["title"], "skill": m["skill"], "to_level": m["to_level"],
                        "hours": m["hours"], "prereqs": m["prereqs"], "priority": s["priority"], "essential": s["essential"], "direct": s["direct"],
                        "status": "scheduled", "rationale": why, "resource": _resource(ctx, emp, m["skill"]), "eval": ev,
                        "alloc": [], "start": None, "end": None})

    cp = CAPSTONES[track]
    rub = ctx.rubric_current[cp["template"]]
    title = (prof.get("assignment") or {}).get("title", "")
    capstone = {"type": cp["type"], "template_id": rub["template_id"], "rubric_version": rub["version"],
                "task": rub["task_template"].format(task=cp["task"] + (f" ({title})" if title else "")), "criteria": rub["criteria"],
                "pass_threshold": rub["pass_threshold"], "reviewer": _reviewer(ctx, rub["reviewer_role"], "behaviour", prof, hr),
                "signoff": "HUMAN_REQUIRED", "advisory_only": track == "promotion", "fixed_to_target": cp["fixed"], "date": None, "status": "PENDING"}
    jd = ctx.effective_jd(prof)
    plan = {
        "plan_id": f"PLAN-{emp}", "employee_id": emp, "employee_name": hr["name"], "track": track, "as_of": iso(as_of), "plan_start": iso(C.PLAN_START),
        "inputs": {"jd": ({"jd_id": jd["jd_id"], "version": jd["version"], "repinned": bool(prof.get("jd_version_effective"))} if jd else None),
                   "rubric_versions": sorted({f"{m['eval']['template_id']}@v{m['eval']['rubric_version']}" for m in modules} | {f"{rub['template_id']}@v{rub['version']}"}),
                   "feature_registry_version": registry_version, "planner_rules_version": CUR.RULES["version"],
                   "quality_rules_version": C.QUALITY_RULES_VERSION, "feature_snapshot_hash": SCH.feats_hash(feats),
                   "module_catalog_hash": sha(sorted((k, v["hours"], tuple(v["prereqs"])) for k, v in ctx.modules.items()))[:16]},
        "modules": modules, "capstone": capstone, "risk": {}, "actions": [],
        "decision_authority": "HUMAN: plan is a recommendation; manager/L&D partner approval required. No promotion or probation decision is produced.",
    }
    target = pdate(feats["target_date"])
    plan["actions"] = SCH.fit_to_target(plan, feats["daily_capacity_hours"], target)
    viol = SCH.validate_timeline(plan, feats["daily_capacity_hours"])
    plan["invariants"] = {"ok": not viol, "violations": viol}
    sched = [m for m in plan["modules"] if m["status"] == "scheduled"]
    plan["summary"] = {"fit_score": feats["fit_score"], "gap_count": feats["gap_count"], "unsaid_delta": feats["unsaid_delta"],
                       "modules_scheduled": len(sched), "modules_deferred": len(plan["modules"]) - len(sched),
                       "total_hours": round(sum(m["hours"] for m in sched), 1), "avg_weekly_hours": feats["avg_weekly_hours"]}
    return plan


def content_hash(plan: dict) -> str:
    """Hash of the plan *content* (independent of version number / approval status) -> reproducibility checks."""
    core = {k: v for k, v in plan.items() if k not in ("version", "status", "approvals", "recalculated_as_of", "history")}
    return sha(core)[:16]
