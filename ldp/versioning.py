"""Run manifests, dataset snapshots, reproducibility verification and rollback.

A manifest pins: source file hashes, silver dataset hashes, catalogue versions, feature-registry version, quality / planner rule
versions, code hash and the content hash of every generated plan. `verify` recomputes plans from the pinned inputs and proves
they are bit-for-bit reproducible."""
from __future__ import annotations

import shutil
from pathlib import Path

from . import config as C
from . import feature_store as FS
from . import features as F
from . import planner as PL
from . import planstore as PS
from .context import Context
from .util import audit, file_sha, jdump, pdate, read_json, sha, utcnow, write_json

CODE_DIR = Path(__file__).resolve().parent


def _hash_tree(root: Path, base: Path) -> dict:
    return {p.relative_to(base).as_posix(): file_sha(p) for p in sorted(root.rglob("*")) if p.is_file()} if root.exists() else {}


def code_hash() -> str:
    return sha({p.name: file_sha(p) for p in sorted(CODE_DIR.glob("*.py"))})[:16]


def snapshot(run_id: str, ctx: Context, plan_ids: list[str]) -> dict:
    silver = _hash_tree(C.SILVER, C.ROOT)
    manifest = {
        "run_id": run_id, "created_at": utcnow(), "as_of": C.AS_OF.isoformat(), "plan_start": C.PLAN_START.isoformat(),
        "source_hashes": _hash_tree(C.SRC, C.ROOT), "silver_hashes": silver, "dataset_version": sha(silver)[:12],
        "catalog_versions": {"jds": sorted(f"{j['jd_id']}@v{j['version']}:{j['status']}" for j in ctx.jds.values()),
                             "rubrics": sorted(f"{k[0]}@v{k[1]}:{v['status']}" for k, v in ctx.rubrics.items()),
                             "modules_hash": sha(sorted(ctx.modules))[:12]},
        "feature_registry_version": F.registry_version(), "quality_rules_version": C.QUALITY_RULES_VERSION,
        "planner_rules_version": C.PLANNER_RULES_VERSION, "extractor_version": C.EXTRACTOR_VERSION, "code_hash": code_hash(),
        "plans": {pid: {"version": PS.current_version(pid), "initial_content_hash": PS.list_versions(pid)[0]["content_hash"]} for pid in plan_ids},
    }
    snap = C.VERSIONS / "snapshots" / run_id
    if snap.exists():
        shutil.rmtree(snap)
    shutil.copytree(C.SILVER, snap)
    write_json(C.VERSIONS / "runs" / f"{run_id}.json", manifest)
    with open(C.VERSIONS / "ledger.jsonl", "a", encoding="utf-8") as f:
        f.write(jdump({"run_id": run_id, "created_at": manifest["created_at"], "dataset_version": manifest["dataset_version"],
                       "registry": manifest["feature_registry_version"], "code_hash": manifest["code_hash"]}) + "\n")
    audit("versioning", "manifest_written", run=run_id, dataset_version=manifest["dataset_version"], registry=manifest["feature_registry_version"])
    return manifest


def latest_run_id() -> str | None:
    p = C.VERSIONS / "ledger.jsonl"
    if not p.exists():
        return None
    lines = [l for l in p.read_text(encoding="utf-8").splitlines() if l.strip()]
    import json
    return json.loads(lines[-1])["run_id"] if lines else None


def verify(run_id: str | None = None) -> dict:
    run_id = run_id or latest_run_id()
    m = read_json(C.VERSIONS / "runs" / f"{run_id}.json")
    if not m:
        raise KeyError(f"no manifest for {run_id}")
    rep = {"run_id": run_id, "checks": {}}
    cur_src = _hash_tree(C.SRC, C.ROOT)
    rep["checks"]["sources_unchanged"] = cur_src == m["source_hashes"]
    rep["checks"]["silver_unchanged"] = _hash_tree(C.SILVER, C.ROOT) == m["silver_hashes"]
    rep["checks"]["feature_registry_same"] = F.registry_version() == m["feature_registry_version"]
    rep["checks"]["code_unchanged"] = code_hash() == m["code_hash"]
    ctx = Context()
    as_of, ok, detail = pdate(m["as_of"]), True, {}
    for pid, info in m["plans"].items():
        emp = pid.replace("PLAN-", "")
        feats = FS.json_roundtrip(F.compute_all(ctx, emp, as_of))
        fresh = PL.generate_plan(ctx, emp, feats, as_of, m["feature_registry_version"])
        h = PL.content_hash(fresh)
        detail[pid] = {"recomputed_hash": h, "recorded_hash": info["initial_content_hash"], "match": h == info["initial_content_hash"]}
        ok &= detail[pid]["match"]
    rep["checks"]["plans_reproduced_bit_for_bit"] = ok
    rep["plan_detail"] = detail
    rep["reproducible"] = all(rep["checks"].values())
    audit("versioning", "verify", "INFO" if rep["reproducible"] else "ERROR", run=run_id, reproducible=rep["reproducible"])
    return rep
