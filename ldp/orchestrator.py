"""End-to-end orchestration:  ingest -> quality gates -> feature store -> plan & evaluation generation -> schedule event listener.

Stage-level logging (start/end/duration/status), failure handling (critical-stage failure halts downstream and marks the run
FAILED; record-level failures are isolated and reported), run manifest + OLAP run fact."""
from __future__ import annotations

import time
import traceback
from datetime import datetime, timezone

from . import config as C
from . import curate, drift, events, ingest
from . import feature_store as FS
from . import features as F
from . import planner as PL
from . import planstore as PS
from . import storage as S
from . import versioning
from .context import Context
from .util import audit, jdump, set_run, utcnow, write_json


class StageFailure(Exception):
    pass


def _stage(run: dict, name: str, fn, critical: bool = True, echo: bool = True):
    t0 = time.perf_counter()
    audit(name, "stage_start")
    try:
        out = fn()
        dt = round(time.perf_counter() - t0, 3)
        run["stages"].append({"stage": name, "status": "OK", "seconds": dt})
        audit(name, "stage_end", status="OK", seconds=dt)
        if echo:
            print(f"  [{len(run['stages'])}] {name:<18} OK      {dt:>6.2f}s")
        return out
    except Exception as e:
        dt = round(time.perf_counter() - t0, 3)
        run["stages"].append({"stage": name, "status": "FAILED", "seconds": dt, "error": str(e)})
        audit(name, "stage_end", "ERROR", status="FAILED", seconds=dt, error=str(e), trace=traceback.format_exc(limit=3))
        if echo:
            print(f"  [{len(run['stages'])}] {name:<18} FAILED  {dt:>6.2f}s  {e}")
        if critical:
            raise StageFailure(f"{name}: {e}") from e
        return None


def run_pipeline(echo: bool = True, replan: bool = False, employee_id: str | None = None) -> dict:
    run_id = "R-" + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%f")[:-3]
    set_run(run_id, echo=False)
    mode = "on_demand" if employee_id else "batch"
    run: dict = {"run_id": run_id, "mode": mode, "target_employee": employee_id, "started_at": utcnow(), "stages": [], "status": "RUNNING"}
    if echo:
        print(f"pipeline run {run_id} ({mode})")
    with S.oltp():                          # ensure schemas exist
        pass
    with S.olap():
        pass
    try:
        ing = _stage(run, "ingest", lambda: ingest.ingest_all(run_id), echo=echo)
        run["ingest"] = ing["summary"]
        qrep = _stage(run, "quality_gates", lambda: curate.run_quality_gates(ing, run_id), echo=echo)
        run["quality"] = qrep["counts"]
        run["quality_profiles"] = qrep["profiles"]
        run["profile_summary"] = qrep.get("profile_summary", {})

        def features_stage():
            S_ctx = Context()
            FS.write_registry()
            targets = [employee_id] if employee_id and employee_id in S_ctx.employees() else ([] if employee_id else S_ctx.employees())
            vals = {}
            for emp in targets:
                vals[emp] = FS.materialize(S_ctx, emp, C.AS_OF)
            if not employee_id:
                drift.record_baseline(S_ctx, vals)
            return S_ctx, vals
        ctx, fvals = _stage(run, "feature_store", features_stage, echo=echo)
        run["features"] = {"employees": sorted(fvals), "registry_version": F.registry_version(), "n_features": len(F.ORDER)}

        def plan_stage():
            out = {}
            rv = F.registry_version()
            targets = [employee_id] if employee_id else ctx.employees()
            for emp in targets:
                pid = f"PLAN-{emp}"
                if emp not in ctx.employees():
                    out[pid] = {"status": "SKIPPED_NOT_ELIGIBLE", "error": f"{emp} quarantined or missing"}
                    continue
                try:
                    if PS.current_version(pid) and not replan:
                        out[pid] = {"status": "EXISTS_SKIPPED", "version": PS.current_version(pid)}
                        continue
                    feats = FS.serve(ctx, emp, C.AS_OF)
                    plan = PL.generate_plan(ctx, emp, feats, C.AS_OF, rv)
                    ver = PS.save_plan(plan, "pipeline run " + run_id)
                    out[pid] = {"status": "GENERATED", "version": ver, "modules": plan["summary"]["modules_scheduled"], "hours": plan["summary"]["total_hours"],
                                "at_risk": plan["risk"]["at_risk"], "invariants_ok": plan["invariants"]["ok"]}
                except Exception as e:             # record-level isolation
                    out[pid] = {"status": "FAILED", "error": str(e)}
                    audit("plan_generation", "plan_failed", "ERROR", plan=pid, error=str(e))
            return out
        run["plans"] = _stage(run, "plan_generation", plan_stage, echo=echo)

        run["events"] = _stage(run, "event_listener", lambda: events.process_inbox(once=True), critical=False, echo=echo) or []
        run["status"] = "SUCCESS" if all(s["status"] == "OK" for s in run["stages"]) else "PARTIAL"
        ctx2 = Context()
        manifest_pids = [p for p, r in run["plans"].items() if r["status"] not in ("FAILED", "SKIPPED_NOT_ELIGIBLE")]
        run["manifest"] = {k: v for k, v in versioning.snapshot(run_id, ctx2, manifest_pids).items()
                           if k in ("dataset_version", "feature_registry_version", "code_hash")}
    except StageFailure as e:
        run["status"] = "FAILED"
        run["error"] = str(e)
        audit("orchestrator", "run_failed", "ERROR", error=str(e))
    run["finished_at"] = utcnow()
    write_json(C.LOGS / "runs" / f"{run_id}.json", run)
    with S.olap() as c:
        c.execute("INSERT OR REPLACE INTO fact_pipeline_run VALUES(?,?,?,?,?)", (run_id, run["started_at"], run["finished_at"], run["status"], jdump({k: run.get(k) for k in ("quality", "plans", "ingest")})))
    audit("orchestrator", "run_finished", status=run["status"])
    if echo:
        print(f"  run status: {run['status']}")
    return run
