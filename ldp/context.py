"""Read-side view over Silver (+ dynamic OLTP schedule events). Everything features/planner know comes through here."""
from __future__ import annotations

import copy
import json
from datetime import date

from . import config as C
from . import storage as S
from .nlp import Lexicon
from .util import pdate
from .vectorstore import VectorStore


class Context:
    def __init__(self):
        g = S.silver_get
        self.skills = g("skills")
        self.lex = Lexicon(self.skills)
        self.jds = {(j["jd_id"], j["version"]): j for j in g("jds")}
        self.jd_current = {j["jd_id"]: j for j in g("jds") if j["status"] == "current"}
        self.modules = {m["module_id"]: m for m in g("modules")}
        self.rubrics = {(r["template_id"], r["version"]): r for r in g("rubrics")}
        self.rubric_current = {r["template_id"]: r for r in g("rubrics") if r["status"] == "current"}
        d = g("directory")
        self.directory = d[0] if d else {"people": [], "sme_by_domain": {}}
        self.people = {p["id"]: p for p in self.directory["people"]}
        self.hrms = {h["employee_id"]: h for h in g("hrms")}
        self.skill_matrix = {r["employee_id"]: r["history"] for r in g("skill_matrix")}
        self._profiles = {p["employee_id"]: p for p in g("profiles")}
        self._labels = {l["employee_id"]: l["outcomes"] for l in g("labels")}
        self.static_signals = g("schedule_signals")
        fm = g("feed_meta")
        self.feed_meta = fm[0] if fm else None
        self.expectations_all = g("expectations")
        self.chunks = g("adhoc_chunks")
        self._vs: VectorStore | None = None
        with S.oltp() as c:
            self.dynamic_events = [dict(r) for r in c.execute("SELECT * FROM schedule_events ORDER BY created_at, event_id")]
            self.overrides = [dict(r) for r in c.execute("SELECT * FROM assignment_overrides ORDER BY created_at, id")]

    # ------------------------------------------------------------- lookups
    @property
    def vs(self) -> VectorStore:
        if self._vs is None:
            self._vs = VectorStore.load()
        return self._vs

    def employees(self) -> list[str]:
        return sorted(self._profiles)

    def profile(self, emp: str) -> dict:
        """Feature-safe profile: outcome labels are never present."""
        return copy.deepcopy(self._profiles[emp])

    def labels(self, emp: str) -> dict | None:
        """Outcome labels (promotion decision, PoC outcome, post-training scores). Backtesting/training only."""
        return copy.deepcopy(self._labels.get(emp))

    def effective_jd(self, profile: dict) -> dict | None:
        if not profile.get("jd_id"):
            return None
        ver = profile.get("jd_version_effective") or profile.get("jd_version")
        return self.jds.get((profile["jd_id"], int(ver)))

    def skill_matrix_at(self, emp: str, as_of: date) -> dict:
        best = None
        for h in sorted(self.skill_matrix.get(emp, []), key=lambda h: h["as_of"]):
            if pdate(h["as_of"]) <= as_of:
                best = h
        return dict(best["skills"]) if best else {}

    def signals(self, emp: str, as_of: date) -> list[dict]:
        out = []
        for s in self.static_signals:
            if s["employee_id"] in (emp, "*") and (not s.get("created_at") or pdate(s["created_at"]) <= as_of):
                out.append(s)
        for e in self.dynamic_events:
            if e["employee_id"] == emp and pdate(e["created_at"]) <= as_of:
                p = json.loads(e["payload_json"])
                if p.get("type") in ("capacity_override", "leave", "release_crunch", "shift_change"):
                    out.append({"employee_id": emp, "type": p["type"], "start": p["start"], "end": p["end"],
                                "capacity_factor": p["capacity_factor"], "created_at": e["created_at"], "source": "event",
                                "event_id": e["event_id"]})
        return out

    def deadline_override(self, emp: str, as_of: date) -> str | None:
        v = None
        for o in self.overrides:
            if o["employee_id"] == emp and pdate(o["created_at"]) <= as_of:
                v = o["deadline"]
        return v

    def expectations(self, emp: str, as_of: date) -> list[dict]:
        return [x for x in self.expectations_all if x["employee_id"] == emp and pdate(x["observed_at"]) <= as_of]

    def person(self, pid: str) -> dict:
        return self.people.get(pid, {"id": pid, "name": pid, "role": "unknown"})
