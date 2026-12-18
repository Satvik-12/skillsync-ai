"""Prerequisite-aware module selection and ordering. Pure functions (no I/O) => deterministic & testable."""
from __future__ import annotations

import heapq

from . import config as C

RULES = {
    "version": C.PLANNER_RULES_VERSION,
    "flag_multiplier": {"high": 1.5, "med": 1.25, "low": 1.0, None: 1.0},
    "unsaid_boost": 1.5,          # unsaid expectations are learned first (they bite in week 1)
    "must_have_boost": 2.0,       # PoC must-haves outrank nice-to-haves
    "prereq_priority_epsilon": 0.001,
}


def chains(modules: dict) -> dict[str, list[dict]]:
    out: dict[str, list[dict]] = {}
    for m in modules.values():
        out.setdefault(m["skill"], []).append(m)
    for v in out.values():
        v.sort(key=lambda m: m["to_level"])
    return out


def select_modules(gaps: dict, raw_current: dict, modules: dict) -> dict[str, dict]:
    """gaps: skill -> {current,target,...}.  Returns {module_id: {"skills": [...], "direct": bool}} including prerequisite closure.
    A prerequisite module is dropped when the employee already satisfies its taught level."""
    ch = chains(modules)

    def level_of(skill: str) -> float:
        return gaps[skill]["current"] if skill in gaps else raw_current.get(skill, 0)

    sel: dict[str, dict] = {}

    def add(mid: str, skill: str | None):
        if mid not in sel:
            sel[mid] = {"skills": [], "direct": False}
            for p in modules[mid]["prereqs"]:
                pm = modules[p]
                if level_of(pm["skill"]) < pm["to_level"]:
                    add(p, None)
        if skill:
            sel[mid]["direct"] = True
            if skill not in sel[mid]["skills"]:
                sel[mid]["skills"].append(skill)

    for skill in sorted(gaps):
        g = gaps[skill]
        if g["target"] <= g["current"]:
            continue
        for m in ch.get(skill, []):
            if g["current"] < m["to_level"] <= g["target"]:
                add(m["module_id"], skill)
    return sel


def priorities(sel: dict, gaps: dict, modules: dict, track: str) -> tuple[dict, dict]:
    """Returns (priority, essential) per selected module."""
    R = RULES
    pr: dict[str, float] = {}
    ess: dict[str, bool] = {}
    for mid, info in sel.items():
        best, e = 0.0, False
        for s in info["skills"]:
            g = gaps[s]
            v = g["gap"] * g["weight"] * R["flag_multiplier"].get(g.get("flag"), 1.0)
            if g.get("unsaid"):
                v *= R["unsaid_boost"]
            if track == "work_stack_shift" and g["essential"]:
                v *= R["must_have_boost"]
            best = max(best, v)
            e = e or g["essential"]
        pr[mid], ess[mid] = best, e
    changed = True
    while changed:                     # prerequisites inherit the urgency/essentiality of their dependents
        changed = False
        for mid in sel:
            for p in modules[mid]["prereqs"]:
                if p in sel:
                    want = pr[mid] + R["prereq_priority_epsilon"]
                    if pr[p] < want:
                        pr[p], changed = want, True
                    if ess[mid] and not ess[p]:
                        ess[p], changed = True, True
    return pr, ess


def topo_order(sel: dict, pr: dict, modules: dict) -> list[str]:
    """Kahn's algorithm; among ready modules, highest priority first, ties by module_id."""
    indeg = {m: sum(1 for p in modules[m]["prereqs"] if p in sel) for m in sel}
    dependents: dict[str, list[str]] = {m: [] for m in sel}
    for m in sel:
        for p in modules[m]["prereqs"]:
            if p in sel:
                dependents[p].append(m)
    heap = [(-pr[m], m) for m, d in indeg.items() if d == 0]
    heapq.heapify(heap)
    out = []
    while heap:
        _, m = heapq.heappop(heap)
        out.append(m)
        for d in dependents[m]:
            indeg[d] -= 1
            if indeg[d] == 0:
                heapq.heappush(heap, (-pr[d], d))
    if len(out) != len(sel):
        raise ValueError("prerequisite cycle in selected modules")
    return out


def module_sequence(gaps: dict, raw_current: dict, modules: dict, track: str) -> list[dict]:
    sel = select_modules(gaps, raw_current, modules)
    pr, ess = priorities(sel, gaps, modules, track)
    order = topo_order(sel, pr, modules)
    return [{"module_id": m, "priority": round(pr[m], 3), "essential": ess[m], "direct": sel[m]["direct"],
             "skills": sorted(sel[m]["skills"])} for m in order]
