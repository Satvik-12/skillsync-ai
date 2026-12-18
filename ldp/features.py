"""Unified feature definitions. ONE implementation is used for offline (backtests/training sets) and online (serving):
    compute_all(ctx, employee_id, as_of) -> {feature: value}
Safeguards
  * Point-in-time (PIT) view: every source is filtered to records dated <= as_of. Outcome labels are not reachable from PIT.
  * Training/serving skew: same code path + versioned registry; online values are re-derived and compared (feature_store.check_skew).
  * Fairness: fitment/gap features never read schedule signals (leave, shifts, crunches only change *when*, never *what*).
"""
from __future__ import annotations

import hashlib
import inspect
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Callable

from . import capacity as CAP
from . import config as C
from . import curriculum as CUR
from .nlp import extract_resume_skills, feedback_signals, parse_brief
from .util import pdate

SEV_W = {"low": 0.5, "med": 1.0, "high": 2.0}
SEV_RANK = {None: 0, "low": 1, "med": 2, "high": 3}


@dataclass
class FeatureDef:
    name: str
    version: str
    tracks: list
    source: str
    formula: str
    safeguards: list
    schedule_dependent: bool
    fn: Callable = field(repr=False, default=None)


REGISTRY: dict[str, FeatureDef] = {}
ORDER: list[str] = []


def feature(name, version, tracks, source, formula, safeguards, schedule_dependent=False):
    def deco(fn):
        REGISTRY[name] = FeatureDef(name, version, tracks, source, formula, safeguards, schedule_dependent, fn)
        ORDER.append(name)
        return fn
    return deco


ALL = ["onboarding", "promotion", "work_stack_shift"]


class PIT:
    """Point-in-time view of one employee at `as_of`. No access to outcome labels."""

    def __init__(self, ctx, emp: str, as_of: date):
        self.ctx, self.emp, self.as_of = ctx, emp, as_of
        self.profile = ctx.profile(emp)
        self.hr = ctx.hrms[emp]
        self.track = self.profile["track"]
        self.values: dict = {}

    def get(self, name: str):
        if name not in self.values:
            self.values[name] = REGISTRY[name].fn(self)
        return self.values[name]

    # PIT-filtered sources
    def appraisals(self):
        return sorted([a for a in self.profile.get("appraisals", []) if pdate(a["date"]) <= self.as_of], key=lambda a: a["date"])

    def feedback360(self):
        return [a for a in self.profile.get("feedback_360", []) if pdate(a["date"]) <= self.as_of]

    def interview(self):
        iv = self.profile.get("interview") or {}
        return iv if iv and pdate(iv.get("date", self.as_of)) <= self.as_of else {}

    def jd(self):
        return self.ctx.effective_jd(self.profile)

    def brief(self):
        a = self.profile.get("assignment")
        return parse_brief(a["brief_text"], self.ctx.lex) if a else {"must": {}, "nice": {}}

    def deadline(self) -> date | None:
        a = self.profile.get("assignment")
        if not a:
            return None
        return pdate(self.ctx.deadline_override(self.emp, self.as_of) or a["deadline"])

    def signals(self):
        return self.ctx.signals(self.emp, self.as_of)


# ----------------------------------------------------------------------------- fitment & gap features
@feature("current_skill_levels", "1", ALL, "resume_text | HRMS skill matrix (<= as_of)",
         "onboarding: years->level from resume ('N yrs': <1:1, <2:2, <4:3, <6:4, else 5; bare mention: 1); others: latest skill-matrix snapshot with as_of <= t",
         ["skill-matrix snapshots after as_of ignored", "no outcome labels read"])
def f_current(p: PIT):
    if p.track == "onboarding":
        return extract_resume_skills(p.profile.get("resume_text", ""), p.ctx.lex)
    return p.ctx.skill_matrix_at(p.emp, p.as_of)


@feature("evidence_flags", "1", ALL, "interview gaps (<= as_of) | appraisal & 360 improvement sentences (<= as_of)",
         "max severity per skill from interview gaps or improvement cues in appraisal/360 text",
         ["appraisals/360 dated after as_of excluded", "labels excluded"])
def f_flags(p: PIT):
    flags: dict[str, str] = {}

    def up(skill, sev):
        if SEV_RANK[sev] > SEV_RANK[flags.get(skill)]:
            flags[skill] = sev
    for g in p.interview().get("gaps", []):
        names = p.ctx.lex.names(g["skill"])
        if names:
            up(names[0], g.get("severity", "med"))
    for a in p.appraisals() + p.feedback360():
        for s in feedback_signals(a["text"], p.ctx.lex):
            if s["polarity"] == "improve":
                up(s["skill"], s["severity"])
    return flags


@feature("target_skill_levels", "1", ALL, "effective JD requirements | PoC brief must/nice | unsaid expectations (<= as_of)",
         "skill -> {level, weight, essential, unsaid}. JD: requirement level/weight. PoC: must-have weight 2 (essential), nice weight 1. "
         "Unsaid expectation not in JD: level=2, weight 1.5",
         ["JD pinned by (id, version); outdated versions re-pinned by quality gate", "expectations observed after as_of excluded"])
def f_target(p: PIT):
    t: dict[str, dict] = {}
    if p.track in ("onboarding", "promotion"):
        jd = p.jd()
        for k, (lvl, w) in (jd["requirements"].items() if jd else []):
            t[k] = {"level": lvl, "weight": w, "essential": True, "unsaid": False, "source": f"{jd['jd_id']}@v{jd['version']}"}
    else:
        b = p.brief()
        for k, lvl in b["must"].items():
            t[k] = {"level": lvl, "weight": 2.0, "essential": True, "unsaid": False, "source": "poc_brief:must"}
        for k, lvl in b["nice"].items():
            t[k] = {"level": lvl, "weight": 1.0, "essential": False, "unsaid": False, "source": "poc_brief:nice"}
    for e in p.ctx.expectations(p.emp, p.as_of):
        sk = e["skill"]
        if sk and not e["in_jd"] and sk not in t:
            t[sk] = {"level": C.UNSAID_LEVEL, "weight": 1.5, "essential": True, "unsaid": True, "source": "unsaid_expectation"}
    return t


@feature("skill_gaps", "1", ALL, "current_skill_levels, target_skill_levels, evidence_flags",
         "gap = max(0, target - current'); current' = min(current, target-1) when a HIGH-severity weakness is flagged (evidence discount)",
         ["schedule signals never read", "interview/appraisal evidence only from <= as_of"])
def f_gaps(p: PIT):
    cur, tgt, flags = p.get("current_skill_levels"), p.get("target_skill_levels"), p.get("evidence_flags")
    out = {}
    for sk, t in tgt.items():
        c = cur.get(sk, 0)
        fl = flags.get(sk)
        if fl == "high" and c >= t["level"]:
            c = t["level"] - 1
        out[sk] = {"current": c, "target": t["level"], "gap": max(0, t["level"] - c), "weight": t["weight"],
                   "essential": t["essential"], "unsaid": t["unsaid"], "flag": fl}
    return out


@feature("fit_score", "1", ALL, "skill_gaps", "sum_w(weight * min(current/target, 1)) / sum_w(weight), excluding unsaid targets",
         ["schedule signals never read"])
def f_fit(p: PIT):
    g = {k: v for k, v in p.get("skill_gaps").items() if not v["unsaid"]}
    den = sum(v["weight"] for v in g.values())
    return round(sum(v["weight"] * min(v["current"] / v["target"], 1.0) for v in g.values()) / den, 4) if den else None


@feature("gap_count", "1", ALL, "skill_gaps", "count(skills with gap > 0)", ["schedule signals never read"])
def f_gap_count(p: PIT):
    return sum(1 for v in p.get("skill_gaps").values() if v["gap"] > 0)


@feature("max_gap", "1", ALL, "skill_gaps", "max(gap)", ["schedule signals never read"])
def f_max_gap(p: PIT):
    return max([v["gap"] for v in p.get("skill_gaps").values()] or [0])


@feature("evidence_strength", "1", ["onboarding", "promotion"], "interview (<= as_of) | appraisals & 360 (<= as_of)",
         "onboarding: P/(P + sum severity weights of gaps); promotion: 0.6*recency-weighted appraisal/5 + 0.4*mean(360)/5",
         ["appraisals/360 after as_of excluded (no future promotion signal)"])
def f_strength(p: PIT):
    if p.track == "onboarding":
        iv = p.interview()
        pos = len(iv.get("positives", []))
        den = pos + sum(SEV_W[g.get("severity", "med")] for g in iv.get("gaps", []))
        return round(pos / den, 4) if den else None
    if p.track == "promotion":
        ap, fb = p.appraisals(), p.feedback360()
        if not ap or not fb:
            return None
        wts = list(range(1, len(ap) + 1))
        a = sum(w * x["rating"] for w, x in zip(wts, ap)) / sum(wts) / 5
        f = sum(x["score"] for x in fb) / len(fb) / 5
        return round(0.6 * a + 0.4 * f, 4)
    return None


@feature("improvement_severity", "1", ["onboarding", "promotion"], "evidence_flags", "mean(severity weight over flagged skills) / 2  (0..1)",
         ["flags derived only from <= as_of evidence"])
def f_improve(p: PIT):
    fl = p.get("evidence_flags")
    return round(sum(SEV_W[s] for s in fl.values()) / len(fl) / 2, 4) if fl else 0.0


@feature("unsaid_items", "1", ALL, "silver.expectations (Week-1 notes, KT docs, meeting notes, transcripts)",
         "expectations observed <= as_of that are NOT covered by the effective JD / brief, with provenance",
         ["observed_at <= as_of", "PII-masked text only"])
def f_unsaid_items(p: PIT):
    return [{"skill": e["skill"], "text": e["text"], "confidence": e["confidence"], "sources": [x["ref"] for x in e["provenance"]]}
            for e in p.ctx.expectations(p.emp, p.as_of) if not e["in_jd"]]


@feature("unsaid_delta", "1", ALL, "unsaid_items", "count(unsaid items)", ["observed_at <= as_of"])
def f_unsaid_delta(p: PIT):
    return len(p.get("unsaid_items"))


@feature("promotion_readiness_gap", "1", ["promotion"], "fit_score, appraisals, 360",
         "1 - (0.5*fit_score + 0.3*recency-weighted appraisal/5 + 0.2*mean(360 score)/5)",
         ["future appraisal / promotion outcome never visible", "advisory only: no promotion decision is produced"])
def f_readiness(p: PIT):
    if p.track != "promotion":
        return None
    ap, fb = p.appraisals(), p.feedback360()
    if not ap or not fb:
        return None
    wts = list(range(1, len(ap) + 1))
    a = sum(w * x["rating"] for w, x in zip(wts, ap)) / sum(wts) / 5
    f = sum(x["score"] for x in fb) / len(fb) / 5
    return round(1 - (0.5 * p.get("fit_score") + 0.3 * a + 0.2 * f), 4)


@feature("target_date", "1", ALL, "assignment deadline (+ latest approved override <= as_of) | join_date+90d | promotion cycle",
         "PoC: deadline; onboarding: join_date + 90d; promotion: cycle date", ["deadline overrides applied only if created_at <= as_of"])
def f_target_date(p: PIT):
    if p.track == "work_stack_shift":
        return p.deadline().isoformat()
    if p.track == "onboarding":
        return (pdate(p.hr["join_date"]) + timedelta(days=C.ONBOARDING_DAYS)).isoformat()
    return C.PROMOTION_CYCLE_DATE.isoformat()


@feature("module_sequence", "1", ALL, "skill_gaps, current_skill_levels, module catalogue",
         "prerequisite closure of modules covering gaps, topologically ordered by priority = gap*weight*flag_mult*(unsaid_boost|must_boost)",
         ["catalogue validated (no cycles / dangling prerequisites) before use", "schedule signals never read"])
def f_sequence(p: PIT):
    return CUR.module_sequence(p.get("skill_gaps"), p.get("current_skill_levels"), p.ctx.modules, p.track)


@feature("stack_delta", "1", ["work_stack_shift"], "skill_gaps", "target platform skills with gap > 0: [{skill,current,target,gap}]", ["schedule signals never read"])
def f_stack_delta(p: PIT):
    if p.track != "work_stack_shift":
        return None
    return [{"skill": k, "current": v["current"], "target": v["target"], "gap": v["gap"]}
            for k, v in sorted(p.get("skill_gaps").items()) if v["gap"] > 0 and not v["unsaid"]]


# ----------------------------------------------------------------------------- schedule & capacity features
@feature("base_learning_hours", "1", ALL, "HRMS", "weekly learning hours allotted", [], schedule_dependent=True)
def f_base(p: PIT):
    return float(p.hr.get("base_learning_hours") or C.DEFAULT_BASE_HOURS)


@feature("daily_capacity_hours", "1", ALL, "HRMS leave/shift, calendar (release/audit/travel), holidays, events (<= as_of), base hours",
         "base/5 * min(capacity_factor of overlapping signals) per weekday over 26 weeks from plan start; x0.8 if schedule feed missing",
         ["signals created after as_of excluded", "affects timing only, never fitment"], schedule_dependent=True)
def f_daily(p: PIT):
    fb = p.profile.get("capacity_fallback") or 1.0
    return CAP.daily_capacity(p.get("base_learning_hours"), p.signals(), C.PLAN_START, C.HORIZON_WEEKS, fb)


@feature("weekly_hours_forecast", "1", ALL, "daily_capacity_hours", "sum of daily hours per ISO week, first 12 weeks", [], schedule_dependent=True)
def f_weekly(p: PIT):
    return [{"week": w, "hours": h} for w, h in CAP.weekly(p.get("daily_capacity_hours"))[:12]]


@feature("avg_weekly_hours", "1", ALL, "weekly_hours_forecast", "mean(weekly hours, first 12 weeks)", [], schedule_dependent=True)
def f_avg(p: PIT):
    w = p.get("weekly_hours_forecast")
    return round(sum(x["hours"] for x in w) / len(w), 3) if w else 0.0


@feature("high_load_windows", "1", ALL, "schedule signals (<= as_of)", "signals with capacity_factor <= 0.5 (excl. holidays/milestones)",
         ["signals created after as_of excluded"], schedule_dependent=True)
def f_windows(p: PIT):
    return sorted([{"type": s["type"], "start": s["start"], "end": s["end"], "factor": float(s["capacity_factor"])}
                   for s in p.signals() if s["type"] not in ("holiday", "poc_milestone") and float(s["capacity_factor"]) <= 0.5],
                  key=lambda w: (w["start"], w["type"]))


@feature("ramp_urgency", "1", ["work_stack_shift"], "module_sequence, daily_capacity_hours, target_date",
         "min(1, required module hours / learning hours available between plan start and target date)",
         ["capacity-dependent by design (urgency, not fitment)"], schedule_dependent=True)
def f_urgency(p: PIT):
    if p.track != "work_stack_shift":
        return None
    need = sum(p.ctx.modules[m["module_id"]]["hours"] for m in p.get("module_sequence"))
    avail = CAP.hours_between(p.get("daily_capacity_hours"), C.PLAN_START, pdate(p.get("target_date")))
    return round(min(1.0, need / avail), 4) if avail > 0 else 1.0


# ----------------------------------------------------------------------------- registry helpers
def registry_version() -> str:
    h = hashlib.sha256()
    for n in ORDER:
        d = REGISTRY[n]
        h.update(f"{d.name}|{d.version}|{d.formula}|{inspect.getsource(d.fn)}".encode())
    return h.hexdigest()[:12]


def describe() -> list[dict]:
    return [{"name": d.name, "version": d.version, "tracks": d.tracks, "source": d.source, "formula": d.formula,
             "safeguards": d.safeguards, "schedule_dependent": d.schedule_dependent} for d in (REGISTRY[n] for n in ORDER)]


def compute_all(ctx, emp: str, as_of: date) -> dict:
    p = PIT(ctx, emp, as_of)
    return {n: p.get(n) for n in ORDER}
