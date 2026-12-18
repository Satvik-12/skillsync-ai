"""Feature store: registry (metadata) + offline store (OLAP, keyed by as_of) + online store (OLTP, latest).
Both stores are written by the same materialize() call from the same compute_all() code path."""
from __future__ import annotations

import json
from datetime import date

from . import config as C
from . import features as F
from . import storage as S
from .util import audit, jdump, pdate, sha, utcnow, write_json, read_json, read_jsonl


# ------------------------------------------------------------------ registry metadata
def write_registry() -> dict:
    """Persist registry metadata + version history (names, sources, formulas, safeguards)."""
    ver = F.registry_version()
    doc = {"registry_version": ver, "features": F.describe()}
    write_json(C.FEATURE_DIR / "registry.json", doc)
    hist = C.FEATURE_DIR / "registry_history.jsonl"
    known = [h["registry_version"] for h in read_jsonl(hist)]
    if ver not in known:
        with open(hist, "a", encoding="utf-8") as f:
            f.write(jdump({"registry_version": ver, "ts": utcnow(), "n_features": len(doc["features"])}) + "\n")
    return doc


def json_roundtrip(vals: dict) -> dict:
    """Normalise python values exactly as they come back from the online store (JSON types)."""
    return json.loads(jdump(vals))


# ------------------------------------------------------------------ materialisation
def materialize(ctx, emp: str, as_of: date, persist: bool = True) -> dict:
    vals = F.compute_all(ctx, emp, as_of)
    if persist:
        rv, now = F.registry_version(), utcnow()
        with S.olap() as c:
            c.executemany("INSERT OR REPLACE INTO fact_feature_offline VALUES(?,?,?,?,?,?)",
                          [(emp, as_of.isoformat(), n, jdump(v), F.REGISTRY[n].version, rv) for n, v in vals.items()])
            c.execute("DELETE FROM fact_skill_gap WHERE employee_id=? AND as_of=?", (emp, as_of.isoformat()))
            c.executemany("INSERT INTO fact_skill_gap VALUES(?,?,?,?,?,?,?,?)",
                          [(emp, as_of.isoformat(), k, g["current"], g["target"], g["gap"], g["weight"], int(g["unsaid"]))
                           for k, g in vals["skill_gaps"].items()])
        with S.oltp() as c:
            c.executemany("INSERT OR REPLACE INTO feature_online VALUES(?,?,?,?,?,?,?)",
                          [(emp, n, jdump(v), F.REGISTRY[n].version, rv, as_of.isoformat(), now) for n, v in vals.items()])
        audit("features", "materialized", employee=emp, as_of=as_of.isoformat(), n=len(vals), registry=rv)
    return vals


def get_online(emp: str, names: list[str] | None = None) -> dict:
    with S.oltp() as c:
        rows = c.execute("SELECT feature, value_json, as_of FROM feature_online WHERE entity_id=?", (emp,)).fetchall()
    out = {r["feature"]: json.loads(r["value_json"]) for r in rows if not names or r["feature"] in names}
    return out


def online_as_of(emp: str) -> str | None:
    with S.oltp() as c:
        r = c.execute("SELECT as_of FROM feature_online WHERE entity_id=? LIMIT 1", (emp,)).fetchone()
    return r["as_of"] if r else None


def serve(ctx, emp: str, as_of: date) -> dict:
    """Online retrieval with write-through: stale/missing -> recompute with the same code, then read from the online store."""
    if online_as_of(emp) != as_of.isoformat():
        materialize(ctx, emp, as_of)
    return get_online(emp)


def get_offline(emp: str, as_of: date) -> dict:
    """Latest offline snapshot with snapshot.as_of <= requested as_of (point-in-time lookup)."""
    with S.olap() as c:
        r = c.execute("SELECT MAX(as_of) m FROM fact_feature_offline WHERE entity_id=? AND as_of<=?", (emp, as_of.isoformat())).fetchone()
        if not r or not r["m"]:
            return {}
        rows = c.execute("SELECT feature, value_json FROM fact_feature_offline WHERE entity_id=? AND as_of=?", (emp, r["m"])).fetchall()
    return {x["feature"]: json.loads(x["value_json"]) for x in rows}


# ------------------------------------------------------------------ skew / leakage / fairness controls
def check_skew(ctx, emp: str) -> dict:
    """Recompute at the as_of the online store claims; compare to online values AND to the offline snapshot."""
    as_s = online_as_of(emp)
    if not as_s:
        return {"employee_id": emp, "status": "NO_ONLINE_FEATURES"}
    as_of = pdate(as_s)
    fresh = json.loads(jdump(F.compute_all(ctx, emp, as_of)))
    online, offline = get_online(emp), get_offline(emp, as_of)
    mism = [n for n in fresh if fresh[n] != online.get(n) or fresh[n] != offline.get(n)]
    rep = {"employee_id": emp, "as_of": as_s, "features": len(fresh), "mismatches": mism, "status": "OK" if not mism else "SKEW_DETECTED"}
    audit("features", "skew_check", "INFO" if not mism else "ERROR", **rep)
    return rep


def build_training_frame(ctx, rows: list[tuple[str, date]]) -> list[dict]:
    """Backtest/training set: features from the offline store PIT-joined at as_of; label attached from the label store only if
    the outcome happened strictly AFTER as_of (otherwise the row is rejected as leaky)."""
    out = []
    for emp, as_of in rows:
        feats = get_offline(emp, as_of) or materialize(ctx, emp, as_of, persist=False)
        lab = ctx.labels(emp) or {}
        od = lab.get("outcome_date")
        if od and pdate(od) <= as_of:
            raise ValueError(f"label leakage: outcome for {emp} dated {od} is not after as_of {as_of}")
        out.append({"employee_id": emp, "as_of": as_of.isoformat(), "features": feats, "label": {k: v for k, v in lab.items() if k in ("promotion_decision", "poc_outcome")},
                    "label_date": od})
    return out


def leakage_probe(ctx, emp: str, as_of: date) -> dict:
    """Prove labels/future data cannot influence features: recompute with labels + post-as_of records stripped; must be identical."""
    base = json.loads(jdump(F.compute_all(ctx, emp, as_of)))
    prof = ctx._profiles[emp]
    saved = json.loads(jdump(prof))
    stripped = json.loads(jdump(prof))
    for k in ("appraisals", "feedback_360"):
        stripped[k] = [x for x in stripped.get(k, []) if pdate(x["date"]) <= as_of]
        if not stripped[k]:
            stripped.pop(k)
    ctx._profiles[emp] = stripped
    ctx_labels = ctx._labels.pop(emp, None)
    sm = ctx.skill_matrix.get(emp)
    try:
        # also remove future skill-matrix snapshots
        if sm is not None:
            ctx.skill_matrix[emp] = [h for h in sm if pdate(h["as_of"]) <= as_of]
        clean = json.loads(jdump(F.compute_all(ctx, emp, as_of)))
    finally:
        ctx._profiles[emp] = saved
        if ctx_labels is not None:
            ctx._labels[emp] = ctx_labels
        if sm is not None:
            ctx.skill_matrix[emp] = sm
    diff = [n for n in base if base[n] != clean[n]]
    return {"employee_id": emp, "as_of": as_of.isoformat(), "leak_free": not diff, "differing_features": diff}


def fairness_counterfactual(ctx, emp: str, as_of: date) -> dict:
    """Counterfactual: remove ALL leave/shift/crunch signals. Fitment features (non schedule-dependent) must be unchanged,
    and the module *selection* must be identical; only dates may differ."""
    with_sig = json.loads(jdump(F.compute_all(ctx, emp, as_of)))
    sig_static, dyn = ctx.static_signals, ctx.dynamic_events
    ctx.static_signals = [s for s in sig_static if s["employee_id"] != emp]      # keeps global holidays ("*")
    ctx.dynamic_events = [e for e in dyn if e["employee_id"] != emp]
    try:
        without = json.loads(jdump(F.compute_all(ctx, emp, as_of)))
    finally:
        ctx.static_signals, ctx.dynamic_events = sig_static, dyn
    fit_names = [n for n in F.ORDER if not F.REGISTRY[n].schedule_dependent]
    diff = [n for n in fit_names if with_sig[n] != without[n]]
    return {"employee_id": emp, "fitment_features_checked": len(fit_names), "differing": diff, "invariant": not diff,
            "capacity_changed": with_sig["avg_weekly_hours"] != without["avg_weekly_hours"],
            "avg_weekly_hours_with_signals": with_sig["avg_weekly_hours"], "avg_weekly_hours_without": without["avg_weekly_hours"]}
