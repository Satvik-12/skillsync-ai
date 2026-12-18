"""Quality gates. Every record is validated BEFORE it can reach the feature pipeline.

Severity: ERROR -> quarantine (record never reaches features/plans, routed to a human review queue)
          WARN  -> passes, with a documented fallback where one exists (e.g. outdated JD re-pinned to current)
          INFO  -> recorded for lineage only
Result status: PASS | PASS_WITH_WARNINGS | QUARANTINE
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date

from . import config as C
from . import pii
from .nlp import NEG, POS
from .util import pdate

TRACKS = {"onboarding", "promotion", "work_stack_shift"}
SIGNAL_TYPES = {"leave", "shift", "travel", "release", "audit", "poc_milestone", "holiday", "capacity_override"}


def F(code: str, severity: str, message: str, field: str | None = None) -> dict:
    return {"code": code, "severity": severity, "message": message, "field": field}


@dataclass
class QCtx:
    jds: dict                      # (jd_id, version) -> jd
    jd_current: dict               # jd_id -> jd (status == current)
    hrms: dict                     # employee_id -> row
    skill_matrix_ids: set
    feed_meta: dict | None
    as_of: date = field(default_factory=lambda: C.AS_OF)


@dataclass
class Result:
    record_id: str
    entity: str
    status: str
    findings: list
    masked: dict
    fallbacks: list

    @property
    def errors(self):
        return [f for f in self.findings if f["severity"] == "ERROR"]

    @property
    def warnings(self):
        return [f for f in self.findings if f["severity"] == "WARN"]


def _date_ok(val, code, field_, findings) -> date | None:
    try:
        return pdate(val)
    except Exception:
        findings.append(F(code, "ERROR", f"unparseable date {val!r}", field_))
        return None


def validate_profile(rec: dict, q: QCtx) -> Result:
    rid = rec.get("record_id") or f"PROF-{rec.get('employee_id', 'UNKNOWN')}"
    findings: list[dict] = []
    fallbacks: list[dict] = []

    # 1. privacy scrubbing first: everything downstream sees masked text only
    masked, pf = pii.mask_obj(rec)
    seen = set()
    for x in pf:
        key = (x["type"], x["path"])
        if key in seen:
            continue
        seen.add(key)
        if x["class"] == "SENSITIVE":
            findings.append(F("PII_SENSITIVE_ID", "ERROR", f"{x['type']} found and masked; privacy review required", x["path"]))
        else:
            findings.append(F("PII_CONTACT_MASKED", "WARN", f"{x['type']} found and masked", x["path"]))
    r = masked

    # 2. schema / mandatory fields
    track = r.get("track")
    if track not in TRACKS:
        findings.append(F("INVALID_TRACK", "ERROR", f"track {track!r} not in {sorted(TRACKS)}", "track"))
    emp = r.get("employee_id")
    if not emp:
        findings.append(F("MISSING_MANDATORY_FIELD", "ERROR", "employee_id missing", "employee_id"))
    elif emp not in q.hrms:
        findings.append(F("UNKNOWN_EMPLOYEE", "ERROR", f"{emp} not present in HRMS", "employee_id"))
    as_of = _date_ok(r.get("as_of"), "BAD_DATE", "as_of", findings) if r.get("as_of") else None
    if not r.get("as_of"):
        findings.append(F("MISSING_MANDATORY_FIELD", "ERROR", "as_of missing", "as_of"))
    elif as_of and as_of > q.as_of:
        findings.append(F("FUTURE_DATED_RECORD", "ERROR", f"as_of {as_of} is after pipeline date {q.as_of}", "as_of"))

    def need(path, val):
        if val in (None, "", [], {}):
            findings.append(F("MISSING_MANDATORY_FIELD", "ERROR", f"{path} missing/empty for track {track}", path))
            return False
        return True

    # 3. JD version integrity (required for onboarding & promotion target; optional otherwise)
    jd_required = track in ("onboarding", "promotion")
    if jd_required or r.get("jd_id"):
        if not r.get("jd_id"):
            findings.append(F("MISSING_JD_ID", "ERROR", "jd_id missing", "jd_id"))
        elif r.get("jd_version") in (None, ""):
            findings.append(F("MISSING_JD_VERSION", "ERROR", "jd_version missing: plan could not be reproduced against a pinned JD", "jd_version"))
        else:
            jd = q.jds.get((r["jd_id"], int(r["jd_version"])))
            if not jd:
                findings.append(F("UNKNOWN_JD_VERSION", "ERROR", f"{r['jd_id']} v{r['jd_version']} not in catalogue", "jd_version"))
            elif jd["status"] != "current":
                cur = q.jd_current.get(r["jd_id"])
                findings.append(F("OUTDATED_JD_VERSION", "WARN", f"{r['jd_id']} v{r['jd_version']} superseded by v{cur['version']}; re-pinned", "jd_version"))
                fallbacks.append({"type": "JD_REPIN", "from": r["jd_version"], "to": cur["version"]})

    # 4. track specific mandatory content
    if track == "onboarding":
        need("resume_text", r.get("resume_text"))
        iv = r.get("interview") or {}
        if need("interview", iv):
            need("interview.verdict", iv.get("verdict"))
        need("week1_notes.text", (r.get("week1_notes") or {}).get("text"))
    elif track == "promotion":
        need("appraisals", r.get("appraisals"))
        need("feedback_360", r.get("feedback_360"))
        if emp and emp not in q.skill_matrix_ids:
            findings.append(F("MISSING_MANDATORY_FIELD", "ERROR", "no HRMS skill matrix for promotion candidate", "skill_matrix"))
    elif track == "work_stack_shift":
        a = r.get("assignment") or {}
        if need("assignment", a):
            for k in ("start", "deadline", "brief_text", "target_platform"):
                need(f"assignment.{k}", a.get(k))
            s, d = (_date_ok(a.get(k), "BAD_DATE", f"assignment.{k}", findings) if a.get(k) else None for k in ("start", "deadline"))
            if s and d and s > d:
                findings.append(F("INVALID_DATE_RANGE", "ERROR", "assignment deadline before start", "assignment"))

    # 5. date ranges
    for i, p in enumerate(r.get("projects") or []):
        s, e = pdate(p["start"]) if p.get("start") else None, pdate(p["end"]) if p.get("end") else None
        if s and e and e < s:
            findings.append(F("INVALID_DATE_RANGE", "ERROR", f"project '{p.get('name')}' ends before it starts", f"projects[{i}]"))

    # 6. sharp conflicts in feedback
    iv = r.get("interview") or {}
    pos = {x.get("skill") for x in iv.get("positives", [])}
    for g in iv.get("gaps", []):
        if g.get("skill") in pos and g.get("severity") == "high":
            findings.append(F("CONFLICTING_FEEDBACK", "ERROR", f"interview lists '{g['skill']}' as both a strength and a high-severity gap", "interview"))
    for i, a in enumerate(r.get("appraisals") or []):
        t = a.get("text", "")
        if (a.get("rating", 0) >= 4 and NEG.search(t)) or (a.get("rating", 5) <= 2 and POS.search(t)):
            findings.append(F("CONFLICTING_FEEDBACK", "ERROR", f"appraisal rating {a.get('rating')} contradicts its text", f"appraisals[{i}]"))
    for i, a in enumerate(r.get("feedback_360") or []):
        t = a.get("text", "")
        if (a.get("score", 0) >= 4 and NEG.search(t)) or (a.get("score", 5) <= 2 and POS.search(t)):
            findings.append(F("CONFLICTING_FEEDBACK", "ERROR", f"360 score {a.get('score')} contradicts its text", f"feedback_360[{i}]"))

    # 7. leakage guard visibility (information only: features exclude these by point-in-time rules)
    if as_of:
        late = [x for k in ("appraisals", "feedback_360") for x in (r.get(k) or []) if x.get("date") and pdate(x["date"]) > as_of]
        if late:
            findings.append(F("POST_ASOF_RECORDS_EXCLUDED", "INFO", f"{len(late)} record(s) dated after as_of will be excluded from features", "appraisals/feedback_360"))
    if r.get("outcomes"):
        findings.append(F("OUTCOME_LABELS_ISOLATED", "INFO", "outcome labels stored apart from feature inputs (never joinable at serving time)", "outcomes"))

    # 8. schedule feed coverage (fallback: conservative default capacity)
    fm = q.feed_meta
    if not fm:
        findings.append(F("SCHEDULE_FEED_MISSING", "WARN", "no schedule feed metadata; default capacity fallback", "schedule"))
        fallbacks.append({"type": "CAPACITY_DEFAULT", "factor": C.FALLBACK_CAPACITY_FACTOR})
    else:
        if (q.as_of - pdate(fm["last_updated"])).days > C.FEED_MAX_AGE_DAYS:
            findings.append(F("SCHEDULE_FEED_STALE", "WARN", f"schedule feed last updated {fm['last_updated']}", "schedule"))
        if emp and emp not in fm.get("employees_covered", []):
            findings.append(F("SCHEDULE_FEED_MISSING_FOR_EMPLOYEE", "WARN", f"{emp} not covered by schedule feed; default capacity fallback", "schedule"))
            fallbacks.append({"type": "CAPACITY_DEFAULT", "factor": C.FALLBACK_CAPACITY_FACTOR})

    errs = [f for f in findings if f["severity"] == "ERROR"]
    warns = [f for f in findings if f["severity"] == "WARN"]
    status = "QUARANTINE" if errs else ("PASS_WITH_WARNINGS" if warns else "PASS")
    return Result(rid, "profile", status, findings, masked, fallbacks)


# ---------------------------------------------------------------- schedule rows / events
def validate_signal(row: dict, hrms: dict) -> list[dict]:
    f: list[dict] = []
    if row.get("type") not in SIGNAL_TYPES:
        f.append(F("INVALID_SIGNAL_TYPE", "ERROR", f"type {row.get('type')!r} unknown", "type"))
    emp = row.get("employee_id")
    if emp != "*" and emp not in hrms:
        f.append(F("UNKNOWN_EMPLOYEE", "ERROR", f"{emp} not in HRMS", "employee_id"))
    s = _date_ok(row.get("start"), "BAD_DATE", "start", f) if row.get("start") else None
    e = _date_ok(row.get("end"), "BAD_DATE", "end", f) if row.get("end") else None
    if s and e and e < s:
        f.append(F("INVALID_DATE_RANGE", "ERROR", "end before start", "end"))
    try:
        cf = float(row.get("capacity_factor"))
        if not 0.0 <= cf <= 1.0:
            raise ValueError
    except (TypeError, ValueError):
        f.append(F("INVALID_CAPACITY_FACTOR", "ERROR", f"capacity_factor {row.get('capacity_factor')!r} not in [0,1]", "capacity_factor"))
    return f


# ---------------------------------------------------------------- catalogue gate
def validate_catalog(modules: list[dict], rubrics: list[dict], skills: set[str]):
    """Returns (valid_modules, quarantined[(module, findings)], warnings[(module_id, finding)])."""
    rub = {(r["template_id"], r["version"]): r for r in rubrics}
    cur = {r["template_id"]: r for r in rubrics if r["status"] == "current"}
    quarantined: dict[str, list[dict]] = {}
    warnings: list[tuple[str, dict]] = []
    by_id: dict[str, dict] = {}
    for m in modules:
        fs: list[dict] = []
        if m["module_id"] in by_id:
            fs.append(F("DUPLICATE_MODULE_ID", "ERROR", "duplicate module_id", "module_id"))
        by_id.setdefault(m["module_id"], m)
        if m["skill"] not in skills:
            fs.append(F("UNKNOWN_SKILL", "ERROR", f"skill {m['skill']!r} not in lexicon", "skill"))
        if not m.get("hours") or m["hours"] <= 0:
            fs.append(F("INVALID_HOURS", "ERROR", "hours must be > 0", "hours"))
        key = (m.get("rubric_template"), m.get("rubric_version"))
        if m.get("rubric_template") not in cur:
            fs.append(F("UNKNOWN_RUBRIC", "ERROR", f"rubric template {m.get('rubric_template')!r} unknown", "rubric_template"))
        elif key not in rub:
            fs.append(F("UNKNOWN_RUBRIC_VERSION", "ERROR", f"rubric {key} unknown", "rubric_version"))
        elif rub[key]["status"] != "current":
            newv = cur[m["rubric_template"]]["version"]
            warnings.append((m["module_id"], F("OUTDATED_RUBRIC_VERSION", "WARN", f"{key[0]} v{key[1]} superseded; re-pinned to v{newv}", "rubric_version")))
            m["rubric_version_pinned"], m["rubric_version"] = key[1], newv
        if fs:
            quarantined[m["module_id"]] = fs
    # cascade: missing / invalid prerequisites, then cycles
    changed = True
    while changed:
        changed = False
        for mid, m in by_id.items():
            if mid in quarantined:
                continue
            for p in m.get("prereqs", []):
                if p not in by_id or p in quarantined:
                    quarantined[mid] = [F("INVALID_PREREQUISITE", "ERROR", f"prerequisite {p} missing or invalid", "prereqs")]
                    changed = True
                    break
    state: dict[str, int] = {}

    def dfs(n, stack):
        state[n] = 1
        for p in by_id[n].get("prereqs", []):
            if p in quarantined:
                continue
            if state.get(p) == 1:
                for c in stack[stack.index(p):] + [p] if p in stack else [p]:
                    quarantined.setdefault(c, [F("PREREQUISITE_CYCLE", "ERROR", f"cycle through {p}", "prereqs")])
            elif p not in state:
                dfs(p, stack + [p])
        state[n] = 2

    for mid in list(by_id):
        if mid not in quarantined and mid not in state:
            dfs(mid, [mid])
    valid = [m for mid, m in by_id.items() if mid not in quarantined]
    return valid, [(by_id[k], v) for k, v in quarantined.items()], warnings
