"""Shared helpers: hashing, dates, structured audit logging, retry with error taxonomy."""
from __future__ import annotations

import hashlib
import json
import sys
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from . import config as C


class TransientError(Exception):
    """Retryable failure (timeout, 5xx, lock)."""


class PermanentError(Exception):
    """Non-retryable failure (corrupt payload, schema break) -> dead letter."""


def utcnow() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def jdump(obj, **kw) -> str:
    return json.dumps(obj, sort_keys=True, ensure_ascii=False, default=str, **kw)


def sha(obj) -> str:
    data = obj if isinstance(obj, (bytes, str)) else jdump(obj)
    if isinstance(data, str):
        data = data.encode()
    return hashlib.sha256(data).hexdigest()


def file_sha(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def pdate(s) -> date:
    if isinstance(s, date):
        return s
    return date.fromisoformat(str(s)[:10])


def iso(d: date) -> str:
    return d.isoformat()


def is_workday(d: date) -> bool:
    return d.weekday() < 5


def monday_of(d: date) -> date:
    return d - timedelta(days=d.weekday())


def write_json(path: Path, obj) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, indent=2, sort_keys=True, ensure_ascii=False, default=str), encoding="utf-8")


def read_json(path: Path, default=None):
    path = Path(path)
    if not path.exists():
        return default
    return json.loads(path.read_text(encoding="utf-8"))


def write_jsonl(path: Path, rows) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        for r in rows:
            f.write(jdump(r) + "\n")


def read_jsonl(path: Path) -> list:
    path = Path(path)
    if not path.exists():
        return []
    return [json.loads(l) for l in path.read_text(encoding="utf-8").splitlines() if l.strip()]


# ---------------------------------------------------------------- audit logging
class _Run:
    id = "R-adhoc"
    echo = False


RUN = _Run()


def set_run(run_id: str, echo: bool = False) -> None:
    RUN.id = run_id
    RUN.echo = echo


def audit(stage: str, event: str, level: str = "INFO", /, **fields) -> dict:
    """Append one structured audit record (JSON lines)."""
    rec = {"ts": utcnow(), "run_id": RUN.id, "stage": stage, "event": event, "level": level, **fields}
    C.LOGS.mkdir(parents=True, exist_ok=True)
    with open(C.LOGS / "audit.jsonl", "a", encoding="utf-8") as f:
        f.write(jdump(rec) + "\n")
    if RUN.echo and level in ("WARN", "ERROR"):
        print(f"    [{level}] {stage}:{event} {fields}", file=sys.stderr)
    return rec


def with_retry(fn, *, stage: str, what: str, attempts: int = 3, base_delay: float = 0.02):
    """Run fn; retry TransientError with exponential backoff; PermanentError propagates immediately."""
    last = None
    for i in range(1, attempts + 1):
        try:
            out = fn()
            if i > 1:
                audit(stage, "retry_succeeded", what=what, attempt=i)
            return out
        except TransientError as e:
            last = e
            audit(stage, "retry", "WARN", what=what, attempt=i, error=str(e))
            time.sleep(base_delay * (2 ** (i - 1)))
    raise PermanentError(f"{what}: retries exhausted ({last})")
