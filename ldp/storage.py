"""Multi-layer storage:

  Bronze  data/lake/bronze      immutable raw envelopes (content-hash addressed, idempotent)
  Silver  data/lake/silver      validated, PII-masked, structured JSONL
  OLAP    data/warehouse        analytical warehouse (SQLite stand-in for DuckDB/Redshift): dims, facts, offline features
  Vector  data/vector           document/vector store (see vectorstore.py)
  OLTP    data/oltp             low-latency operational store: active plans, versions, events, online features, approvals
"""
from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from pathlib import Path

from . import config as C
from .util import jdump, read_jsonl, sha, utcnow, write_jsonl

OLTP_SCHEMA = """
CREATE TABLE IF NOT EXISTS plans(plan_id TEXT PRIMARY KEY, employee_id TEXT, track TEXT, current_version INTEGER, status TEXT, updated_at TEXT);
CREATE TABLE IF NOT EXISTS plan_versions(plan_id TEXT, version INTEGER, content_json TEXT, content_hash TEXT, reason TEXT, event_id TEXT, created_at TEXT, PRIMARY KEY(plan_id, version));
CREATE TABLE IF NOT EXISTS timeline_diffs(diff_id INTEGER PRIMARY KEY AUTOINCREMENT, plan_id TEXT, from_version INTEGER, to_version INTEGER, event_id TEXT, diff_json TEXT, latency_ms REAL, created_at TEXT);
CREATE TABLE IF NOT EXISTS schedule_events(event_id TEXT PRIMARY KEY, employee_id TEXT, type TEXT, payload_json TEXT, created_at TEXT, received_at TEXT);
CREATE TABLE IF NOT EXISTS assignment_overrides(id INTEGER PRIMARY KEY AUTOINCREMENT, employee_id TEXT, deadline TEXT, created_at TEXT, event_id TEXT);
CREATE TABLE IF NOT EXISTS processed_events(event_id TEXT PRIMARY KEY, status TEXT, result_json TEXT, processed_at TEXT);
CREATE TABLE IF NOT EXISTS approvals(id INTEGER PRIMARY KEY AUTOINCREMENT, plan_id TEXT, version INTEGER, approver_id TEXT, approver_role TEXT, decision TEXT, comment TEXT, created_at TEXT);
CREATE TABLE IF NOT EXISTS review_queue(id INTEGER PRIMARY KEY AUTOINCREMENT, record_id TEXT, entity TEXT, reasons_json TEXT, status TEXT, created_at TEXT, run_id TEXT, resolved_by TEXT, resolution_note TEXT, resolved_at TEXT);
CREATE TABLE IF NOT EXISTS feature_online(entity_id TEXT, feature TEXT, value_json TEXT, feature_version TEXT, registry_version TEXT, as_of TEXT, computed_at TEXT, PRIMARY KEY(entity_id, feature));
CREATE TABLE IF NOT EXISTS access_log(id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT, requester_id TEXT, role TEXT, entity TEXT, subject_id TEXT, decision TEXT, detail_json TEXT);
CREATE TABLE IF NOT EXISTS eval_results(id INTEGER PRIMARY KEY AUTOINCREMENT, plan_id TEXT, module_id TEXT, score REAL, passed INTEGER, reviewer_id TEXT, recorded_at TEXT);
"""

OLAP_SCHEMA = """
CREATE TABLE IF NOT EXISTS dim_employee(employee_id TEXT PRIMARY KEY, name TEXT, role TEXT, team TEXT, manager_id TEXT, join_date TEXT, base_learning_hours REAL);
CREATE TABLE IF NOT EXISTS dim_jd(jd_id TEXT, version INTEGER, status TEXT, role TEXT, skill TEXT, level INTEGER, weight REAL);
CREATE TABLE IF NOT EXISTS dim_module(module_id TEXT PRIMARY KEY, skill TEXT, to_level INTEGER, hours REAL, rubric_template TEXT, rubric_version INTEGER, prereqs TEXT);
CREATE TABLE IF NOT EXISTS fact_feature_offline(entity_id TEXT, as_of TEXT, feature TEXT, value_json TEXT, feature_version TEXT, registry_version TEXT, PRIMARY KEY(entity_id, as_of, feature));
CREATE TABLE IF NOT EXISTS fact_skill_gap(employee_id TEXT, as_of TEXT, skill TEXT, current_level REAL, target_level REAL, gap REAL, weight REAL, unsaid INTEGER);
CREATE TABLE IF NOT EXISTS fact_plan_module(plan_id TEXT, version INTEGER, module_id TEXT, seq INTEGER, hours REAL, start_date TEXT, end_date TEXT, eval_date TEXT, status TEXT);
CREATE TABLE IF NOT EXISTS fact_quality(run_id TEXT, entity TEXT, record_id TEXT, status TEXT, n_error INTEGER, n_warn INTEGER, findings_json TEXT);
CREATE TABLE IF NOT EXISTS fact_pipeline_run(run_id TEXT PRIMARY KEY, started_at TEXT, finished_at TEXT, status TEXT, summary_json TEXT);
CREATE TABLE IF NOT EXISTS fact_timeline_diff(plan_id TEXT, from_version INTEGER, to_version INTEGER, event_id TEXT, max_delay_days INTEGER, modules_changed INTEGER, latency_ms REAL, created_at TEXT);
"""


def connect(path: Path) -> sqlite3.Connection:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=15)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    return conn


@contextmanager
def tx(path: Path, schema: str | None = None):
    conn = connect(path)
    try:
        if schema:
            conn.executescript(schema)
            if schema is OLTP_SCHEMA:
                cols = {r["name"] for r in conn.execute("PRAGMA table_info(review_queue)")}
                for col in ("resolved_by", "resolution_note", "resolved_at"):
                    if col not in cols:
                        conn.execute(f"ALTER TABLE review_queue ADD COLUMN {col} TEXT")
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def oltp():
    return tx(C.OLTP_DB, OLTP_SCHEMA)


def olap():
    return tx(C.OLAP_DB, OLAP_SCHEMA)


# ------------------------------------------------------------------ bronze
def bronze_put(category: str, source_id: str, raw: str, run_id: str, meta: dict | None = None) -> tuple[str, Path]:
    """Idempotent, immutable write. Returns (status, path); status in {'written','unchanged'}."""
    h = sha(raw)[:12]
    safe = source_id.replace("\\", "/").replace("/", "__")
    path = C.BRONZE / category / f"{safe}@{h}.json"
    if path.exists():
        return "unchanged", path
    path.parent.mkdir(parents=True, exist_ok=True)
    env = {"source_id": source_id.replace("\\", "/"), "category": category, "content_hash": sha(raw), "ingested_at": utcnow(),
           "run_id": run_id, "meta": meta or {}, "payload_raw": raw}
    path.write_text(jdump(env), encoding="utf-8")
    return "written", path


# ------------------------------------------------------------------ silver
def silver_put(name: str, rows: list) -> Path:
    p = C.SILVER / f"{name}.jsonl"
    write_jsonl(p, rows)
    return p


def silver_get(name: str) -> list:
    return read_jsonl(C.SILVER / f"{name}.jsonl")


# ------------------------------------------------------------------ quarantine / dead letter
def quarantine_put(entity: str, record_id: str, findings: list[dict], masked_payload, run_id: str) -> None:
    """Quarantined payloads are stored PII-masked only. A review-queue item routes them to a human."""
    C.QUARANTINE.mkdir(parents=True, exist_ok=True)
    rec = {"ts": utcnow(), "run_id": run_id, "entity": entity, "record_id": record_id,
           "reasons": [f for f in findings if f["severity"] == "ERROR"], "all_findings": findings,
           "payload_masked": masked_payload}
    with open(C.QUARANTINE / f"{entity}.jsonl", "a", encoding="utf-8") as f:
        f.write(jdump(rec) + "\n")
    with oltp() as c:
        c.execute("INSERT INTO review_queue(record_id, entity, reasons_json, status, created_at, run_id) VALUES(?,?,?,?,?,?)",
                  (record_id, entity, jdump([x["code"] for x in rec["reasons"]]), "OPEN", utcnow(), run_id))


def list_review_queue(status: str | None = None) -> list[dict]:
    with oltp() as c:
        q = "SELECT * FROM review_queue" + (" WHERE status=?" if status else "") + " ORDER BY id"
        rows = c.execute(q, (status,) if status else ()).fetchall()
    return [dict(r) for r in rows]


def resolve_review_item(item_id: int, resolution: str, resolved_by: str, role: str = "ld_partner", note: str = "") -> dict:
    from .util import audit
    if role not in ("ld_partner", "privacy_officer", "manager", "poc_manager") or resolved_by.upper().startswith(("SYS", "AI", "BOT")):
        raise PermissionError(f"{resolved_by} ({role}) is not authorised to resolve quarantine items")
    if resolution not in ("RESOLVED", "DISMISSED"):
        raise ValueError(f"invalid resolution {resolution!r}")
    now = utcnow()
    with oltp() as c:
        row = c.execute("SELECT * FROM review_queue WHERE id=?", (item_id,)).fetchone()
        if not row:
            raise KeyError(f"review_queue item {item_id} not found")
        c.execute("UPDATE review_queue SET status=?, resolved_by=?, resolution_note=?, resolved_at=? WHERE id=?",
                  (resolution, resolved_by, note.strip(), now, item_id))
        updated = dict(c.execute("SELECT * FROM review_queue WHERE id=?", (item_id,)).fetchone())
    audit("quality", "quarantine_resolved", item_id=item_id, resolution=resolution, by=resolved_by, role=role)
    return updated


def dead_letter_put(category: str, source_id: str, error: str, excerpt: str, run_id: str) -> None:
    C.DEAD_LETTER.mkdir(parents=True, exist_ok=True)
    with open(C.DEAD_LETTER / f"{category}.jsonl", "a", encoding="utf-8") as f:
        f.write(jdump({"ts": utcnow(), "run_id": run_id, "source_id": source_id.replace("\\", "/"), "error": error, "excerpt": excerpt[:160]}) + "\n")


def reset_all() -> None:
    import shutil
    for p in (C.LAKE, C.OLAP_DB.parent, C.OLTP_DB.parent, C.VECTOR.parent, C.FEATURE_DIR, C.QUARANTINE, C.LOGS, C.EVENTS,
              C.VERSIONS, C.OUTPUTS):
        if p.exists():
            shutil.rmtree(p)
