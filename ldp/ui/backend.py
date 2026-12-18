"""Thread-safe bridge connecting the Streamlit UI to the pure-Python `ldp` pipeline."""
from __future__ import annotations

import os
import threading
from pathlib import Path
from typing import Any

from ldp import config as C
from ldp import drift, events
from ldp import feature_store as FS
from ldp import planstore as PS
from ldp import rbac, storage as S, synth, versioning
from ldp.context import Context
from ldp.orchestrator import run_pipeline
from ldp.util import read_jsonl

_LOCK = threading.Lock()


def ensure_writable_root() -> Path:
    """Use repo root when writable; fall back to a temp directory on read-only hosts."""
    repo_root = Path(__file__).resolve().parents[2]
    probe = repo_root / "data"
    try:
        probe.mkdir(parents=True, exist_ok=True)
        test_file = probe / ".write_probe"
        test_file.write_text("ok", encoding="utf-8")
        test_file.unlink()
        C.set_root(repo_root)
    except OSError:
        fallback = Path(os.environ.get("TMPDIR", "/tmp")) / "ldp_app"
        fallback.mkdir(parents=True, exist_ok=True)
        C.set_root(fallback)
    return C.ROOT


def bootstrap_if_empty() -> dict[str, Any] | None:
    """Generate synthetic sources and run the initial batch pipeline when state is empty."""
    with _LOCK:
        ensure_writable_root()
        if not C.SRC.exists() or not (C.SRC / "profiles").exists():
            synth.generate(quiet=True)
        if not C.OLTP_DB.exists() or not PS.list_plans():
            return run_pipeline(echo=False, replan=False)
        return latest_run_summary()


def latest_run_summary() -> dict[str, Any] | None:
    runs_dir = C.LOGS / "runs"
    if not runs_dir.exists():
        return None
    files = sorted(runs_dir.glob("*.json"))
    if not files:
        return None
    import json

    return json.loads(files[-1].read_text(encoding="utf-8"))


def trigger_pipeline(replan: bool = False, employee_id: str | None = None, inject_faults: bool = False) -> dict[str, Any]:
    with _LOCK:
        if inject_faults:
            os.environ["LDP_FAULTS"] = "schedule:2,adhoc:1"
        else:
            os.environ.pop("LDP_FAULTS", None)
        try:
            return run_pipeline(echo=False, replan=replan, employee_id=employee_id)
        finally:
            os.environ.pop("LDP_FAULTS", None)


def reset_workspace() -> dict[str, Any]:
    with _LOCK:
        S.reset_all()
        synth.generate(quiet=True)
        return run_pipeline(echo=False, replan=False)


def apply_schedule_event(ev: dict[str, Any]) -> dict[str, Any]:
    with _LOCK:
        return events.handle_event(ev)


def load_overview_data() -> dict[str, Any]:
    latest = latest_run_summary()
    plans = PS.list_plans()
    q_reports = S.silver_get("quality_report")
    prof_summary = (S.silver_get("profile_summary") or [{}])[0]
    audit_rows = read_jsonl(C.LOGS / "audit.jsonl")[-20:]
    return {
        "latest_run": latest,
        "plans": plans,
        "quality_report": q_reports,
        "profile_summary": prof_summary,
        "audit_tail": list(reversed(audit_rows)),
        "review_queue": S.list_review_queue(),
        "quarantined_profiles": read_jsonl(C.QUARANTINE / "profile.jsonl"),
        "dead_letters": read_jsonl(C.DEAD_LETTER / "profiles.jsonl"),
    }


def load_safeguards() -> list[dict[str, Any]]:
    ctx = Context()
    rows: list[dict[str, Any]] = []
    for emp in ctx.employees():
        sk = FS.check_skew(ctx, emp)
        lk = FS.leakage_probe(ctx, emp, C.AS_OF)
        fr = FS.fairness_counterfactual(ctx, emp, C.AS_OF)
        on = FS.get_online(emp)
        rows.append(
            {
                "employee_id": emp,
                "name": ctx.hrms[emp]["name"],
                "fit_score": on.get("fit_score"),
                "gaps": on.get("gap_count"),
                "unsaid": on.get("unsaid_delta"),
                "skew": sk["status"],
                "leak_free": lk["leak_free"],
                "fairness_invariant": fr["invariant"],
                "hrs_with_signals": fr["avg_weekly_hours_with_signals"],
                "hrs_without": fr["avg_weekly_hours_without"],
            }
        )
    return rows


def rbac_preview(subject: str, role: str, requester: str) -> dict[str, Any]:
    ctx = Context()
    plan = PS.load_plan(f"PLAN-{subject}")
    return {
        "profile": rbac.view_profile(ctx, subject, role, requester),
        "schedule": rbac.view_schedule(ctx, subject, role, requester, ctx.signals(subject, C.AS_OF)),
        "plan": rbac.view_plan(ctx, plan, role, requester) if plan else {"note": "no active plan"},
        "access_log_count": _access_count(),
    }


def _access_count() -> int:
    with S.oltp() as c:
        return int(c.execute("SELECT COUNT(*) n FROM access_log").fetchone()["n"])


def run_verify() -> dict[str, Any]:
    return versioning.verify()


def run_drift(simulate: bool = False) -> dict[str, Any]:
    return drift.report(simulate=simulate)
