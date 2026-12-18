"""Monitoring & continual-learning triggers. Each trigger names its signal, threshold, evidence and the recommended action.

  JD_CHANGED            JD / competency-matrix version moved (new promotion bar, new stack)   -> refresh features + replan affected
  STALE_PLAN            plan pinned to superseded JD / rubric / feature-registry version     -> regenerate (human re-approval)
  SCHEDULE_SLIPPAGE     repeated reschedules / cumulative delay per employee                 -> review capacity baseline, escalate
  NEW_TECH_TERMS        terms in briefs/expectations unknown to the skill taxonomy           -> extend taxonomy + catalogue + rubrics
  FEATURE_DISTRIBUTION  PSI of key features vs baseline > 0.25                               -> investigate, retune scoring rules
  RUBRIC_PIN_STALE      catalogue modules still pinned to superseded rubric versions         -> re-pin catalogue
  OUTCOME_PASS_RATE     post-training pass rate per rubric below floor                       -> review rubric difficulty / module quality
"""
from __future__ import annotations

import math
import random

from . import config as C
from . import features as F
from . import planstore as PS
from . import storage as S
from .context import Context
from .util import audit, pdate, read_json, write_json

THRESHOLDS = {"psi": 0.25, "min_samples": 8, "slip_reschedules": 2, "slip_delay_days": 10, "pass_rate_floor": 0.6, "pass_min_n": 5}


def psi(expected: list[float], actual: list[float], bins: int = 5) -> float:
    lo, hi = min(expected + actual), max(expected + actual)
    if hi == lo:
        return 0.0
    edges = [lo + (hi - lo) * i / bins for i in range(bins + 1)]
    edges[-1] += 1e-9

    def dist(xs):
        c = [0] * bins
        for x in xs:
            for i in range(bins):
                if edges[i] <= x < edges[i + 1]:
                    c[i] += 1
                    break
        n = len(xs)
        return [max(v / n, 1e-4) for v in c]
    e, a = dist(expected), dist(actual)
    return round(sum((ai - ei) * math.log(ai / ei) for ei, ai in zip(e, a)), 4)


def record_baseline(ctx: Context, values_by_emp: dict) -> None:
    keys = ("fit_score", "gap_count", "avg_weekly_hours")
    base = {k: [v[k] for v in values_by_emp.values() if v.get(k) is not None] for k in keys}
    p = C.FEATURE_DIR / "baseline.json"
    if not p.exists():
        write_json(p, {"created_for_as_of": C.AS_OF.isoformat(), "features": base})


def report(simulate: bool = False) -> dict:
    ctx = Context()
    T = THRESHOLDS
    triggers: list[dict] = []

    # 1. JD / competency-matrix change
    by_id: dict[str, list] = {}
    for (jid, ver), j in ctx.jds.items():
        by_id.setdefault(jid, []).append(j)
    for jid, versions in by_id.items():
        versions.sort(key=lambda j: j["version"])
        for old, new in zip(versions, versions[1:]):
            o, n = old["requirements"], new["requirements"]
            delta = {"added": sorted(set(n) - set(o)), "removed": sorted(set(o) - set(n)),
                     "raised": sorted(k for k in set(o) & set(n) if n[k][0] > o[k][0]), "lowered": sorted(k for k in set(o) & set(n) if n[k][0] < o[k][0])}
            if any(delta.values()):
                affected = [e for e in ctx.employees() if ctx.profile(e).get("jd_id") == jid]
                triggers.append({"trigger": "JD_CHANGED", "signal": f"{jid} v{old['version']}->v{new['version']}", "evidence": delta,
                                 "affected_employees": affected, "action": "refresh features and replan affected employees; notify L&D partner"})

    # 2. stale plans (pinned inputs behind current catalogue/registry)
    reg = F.registry_version()
    for p in PS.list_plans():
        plan = PS.load_plan(p["plan_id"])
        reasons = []
        jd = plan["inputs"].get("jd")
        if jd and ctx.jd_current.get(jd["jd_id"]) and ctx.jd_current[jd["jd_id"]]["version"] > jd["version"]:
            reasons.append(f"JD {jd['jd_id']} v{jd['version']} < current v{ctx.jd_current[jd['jd_id']]['version']}")
        if plan["inputs"]["feature_registry_version"] != reg:
            reasons.append("feature registry changed")
        if reasons:
            triggers.append({"trigger": "STALE_PLAN", "signal": plan["plan_id"], "evidence": reasons, "action": "regenerate plan; require human re-approval"})

    # 3. schedule slippage
    per: dict[str, dict] = {}
    for d in PS.list_diffs():
        x = per.setdefault(d["plan_id"], {"reschedules": 0, "delay_days": 0})
        x["reschedules"] += 1
        x["delay_days"] += max(d["diff"]["summary"]["projected_end_shift_days"] or 0, 0)
    for pid, x in per.items():
        if x["reschedules"] >= T["slip_reschedules"] or x["delay_days"] >= T["slip_delay_days"]:
            triggers.append({"trigger": "SCHEDULE_SLIPPAGE", "signal": pid, "evidence": x,
                             "action": "review weekly-hours baseline & workload assumptions with manager; consider descoping or extending the window"})

    # 4. new tech terms
    terms = S.silver_get("unknown_terms")
    if terms:
        triggers.append({"trigger": "NEW_TECH_TERMS", "signal": f"{len(terms)} unknown term(s)",
                         "evidence": [{"term": t["term"], "employee": t["employee_id"], "source": t["source"]} for t in terms],
                         "action": "extend skill taxonomy, add catalogue modules + rubric, then re-run quality gates"})

    # 5. rubric pins
    stale = [m["module_id"] for m in ctx.modules.values() if m.get("rubric_version_pinned")]
    if stale:
        triggers.append({"trigger": "RUBRIC_PIN_STALE", "signal": f"{len(stale)} module(s) pinned to superseded rubric", "evidence": stale,
                         "action": "re-pin modules in the catalogue source (gate currently applies a fallback)"})

    # 6. feature distribution (PSI vs baseline)
    base = read_json(C.FEATURE_DIR / "baseline.json", {"features": {}})["features"]
    dist = {}
    if simulate:
        rnd = random.Random(7)
        base = {"fit_score": [min(1, max(0, rnd.gauss(0.72, 0.08))) for _ in range(200)]}
        cur = {"fit_score": [min(1, max(0, rnd.gauss(0.55, 0.12))) for _ in range(200)]}
    else:
        import json as _j
        cur: dict = {k: [] for k in base}
        for e in ctx.employees():
            with S.olap() as c:
                rows = c.execute("SELECT feature, value_json FROM fact_feature_offline WHERE entity_id=? AND as_of=?", (e, C.AS_OF.isoformat())).fetchall()
            for r in rows:
                if r["feature"] in cur and _j.loads(r["value_json"]) is not None:
                    cur[r["feature"]].append(_j.loads(r["value_json"]))
    for k in base:
        if len(base[k]) >= T["min_samples"] and len(cur.get(k, [])) >= T["min_samples"]:
            v = psi(base[k], cur[k])
            dist[k] = v
            if v > T["psi"]:
                triggers.append({"trigger": "FEATURE_DISTRIBUTION", "signal": f"PSI({k})={v}", "evidence": {"threshold": T["psi"], "simulated": simulate},
                                 "action": "investigate population shift; retune scoring rules / re-baseline"})
        else:
            dist[k] = f"insufficient data (n={len(cur.get(k, []))} < {T['min_samples']})"

    # 7. outcome pass-rate
    with S.oltp() as c:
        rows = c.execute("SELECT module_id, passed FROM eval_results").fetchall()
    if rows:
        tpl: dict[str, list] = {}
        for r in rows:
            t = ctx.modules[r["module_id"]]["rubric_template"] if r["module_id"] in ctx.modules else "?"
            tpl.setdefault(t, []).append(r["passed"])
        for t, v in tpl.items():
            if len(v) >= T["pass_min_n"] and sum(v) / len(v) < T["pass_rate_floor"]:
                triggers.append({"trigger": "OUTCOME_PASS_RATE", "signal": f"{t}: {sum(v)}/{len(v)} passed", "evidence": {"floor": T["pass_rate_floor"]},
                                 "action": "review rubric difficulty and module content (concept drift)"})

    rep = {"as_of": C.AS_OF.isoformat(), "thresholds": T, "feature_psi": dist, "triggers": triggers}
    audit("drift", "report", n_triggers=len(triggers), kinds=sorted({t["trigger"] for t in triggers}))
    return rep


def record_eval(plan_id: str, module_id: str, score: float, reviewer_id: str, threshold: float) -> dict:
    from .util import utcnow
    passed = int(score >= threshold)
    with S.oltp() as c:
        c.execute("INSERT INTO eval_results(plan_id, module_id, score, passed, reviewer_id, recorded_at) VALUES(?,?,?,?,?,?)",
                  (plan_id, module_id, score, passed, reviewer_id, utcnow()))
    return {"plan_id": plan_id, "module_id": module_id, "score": score, "passed": bool(passed), "reviewer": reviewer_id}
