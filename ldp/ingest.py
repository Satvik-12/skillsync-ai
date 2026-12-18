"""Ingestion: one connector per data category -> Bronze, with retries, idempotency, dead-letter and audit logs.

Categories
  profiles  employee/role profiles (resumes, interviews, appraisals, 360, Week-1 notes, PoC briefs)
  catalog   learning & rubric catalogues, JDs, skill lexicon, HRMS employees, skill matrices, directory
  schedule  HRMS leave/shift feeds, calendar (sprint/release/audit/PoC milestones), holidays, feed metadata
  adhoc     transcripts, KT documents, meeting notes, guides

Fault injection for demos/tests:  LDP_FAULTS="schedule:2,adhoc:1"  -> first N read attempts of that connector raise TransientError.
"""
from __future__ import annotations

import os
from pathlib import Path

from . import config as C
from . import storage as S
from .util import PermanentError, TransientError, audit, with_retry


class Connector:
    category = ""
    subdir = ""
    pattern = "*"

    def __init__(self):
        spec = dict(x.split(":") for x in os.environ.get("LDP_FAULTS", "").split(",") if ":" in x)
        self._faults_left = int(spec.get(self.category, 0))

    def sources(self) -> list[str]:
        d = C.SRC / self.subdir
        return sorted(p.relative_to(C.SRC).as_posix() for p in d.glob(self.pattern) if p.is_file())

    def read(self, source_id: str) -> str:
        if self._faults_left > 0:
            self._faults_left -= 1
            raise TransientError(f"simulated upstream timeout reading {source_id}")
        p = C.SRC / source_id
        try:
            return p.read_text(encoding="utf-8")
        except FileNotFoundError as e:
            raise PermanentError(f"source disappeared: {source_id}") from e
        except UnicodeDecodeError as e:
            raise PermanentError(f"undecodable source {source_id}: {e}") from e


class ProfileConnector(Connector):
    category, subdir, pattern = "profiles", "profiles", "*.json"


class CatalogConnector(Connector):
    category, subdir, pattern = "catalog", "catalog", "*.json"


class ScheduleConnector(Connector):
    category, subdir = "schedule", "schedule"


class AdhocConnector(Connector):
    category, subdir = "adhoc", "adhoc"


CONNECTORS = [CatalogConnector, ProfileConnector, ScheduleConnector, AdhocConnector]


def ingest_all(run_id: str) -> dict:
    """Returns {"raw": {category: {source_id: raw_text}}, "bronze": {...paths}, "summary": {...}}."""
    raw: dict[str, dict[str, str]] = {}
    bronze: dict[str, dict[str, str]] = {}
    summary: dict[str, dict] = {}
    for cls in CONNECTORS:
        conn = cls()
        cat = conn.category
        raw[cat], bronze[cat] = {}, {}
        stats = {"sources": 0, "written": 0, "unchanged": 0, "dead_lettered": 0, "retried": 0}
        for sid in conn.sources():
            stats["sources"] += 1
            before = conn._faults_left
            try:
                text = with_retry(lambda: conn.read(sid), stage="ingest", what=sid)
                if conn._faults_left != before:
                    stats["retried"] += before - conn._faults_left
            except PermanentError as e:
                stats["dead_lettered"] += 1
                S.dead_letter_put(cat, sid, str(e), "", run_id)
                audit("ingest", "dead_letter", "ERROR", category=cat, source=sid, error=str(e))
                continue
            status, path = S.bronze_put(cat, sid, text, run_id)
            stats[status] += 1
            raw[cat][sid] = text
            bronze[cat][sid] = Path(path).relative_to(C.ROOT).as_posix()
            audit("ingest", f"bronze_{status}", category=cat, source=sid, bytes=len(text))
        summary[cat] = stats
        audit("ingest", "category_done", category=cat, **stats)
    return {"raw": raw, "bronze": bronze, "summary": summary}
