"""Central configuration. All paths are resolved at call time through this module
(`from . import config as C; C.DATA`) so tests can re-point the whole system with set_root()."""
from __future__ import annotations

import os
from datetime import date
from pathlib import Path

# Deterministic "pipeline clock" so runs are reproducible (synthetic data is dated around this).
AS_OF = date(2026, 1, 12)          # Monday of week-1 check-ins
PLAN_START = date(2026, 1, 19)     # plans start the following Monday
HORIZON_WEEKS = 26
DEFAULT_BASE_HOURS = 6.0           # weekly learning hours when HRMS has no value
FALLBACK_CAPACITY_FACTOR = 0.8     # conservative factor when schedule feed is missing
ONBOARDING_DAYS = 90
PROMOTION_CYCLE_DATE = date(2026, 6, 30)
UNSAID_LEVEL = 2                   # level assumed for an unsaid expectation
EVAL_LAG_DAYS = 1                  # checkpoint = next working day after module end
FEED_MAX_AGE_DAYS = 7

QUALITY_RULES_VERSION = "q-1.2"
EXTRACTOR_VERSION = "x-1.1"
PLANNER_RULES_VERSION = "p-1.3"


def _derive(root: Path) -> None:
    g = globals()
    g["ROOT"] = root
    g["DATA"] = root / "data"
    g["SRC"] = g["DATA"] / "source"
    g["LAKE"] = g["DATA"] / "lake"
    g["BRONZE"] = g["LAKE"] / "bronze"
    g["SILVER"] = g["LAKE"] / "silver"
    g["DEAD_LETTER"] = g["LAKE"] / "dead_letter"
    g["OLAP_DB"] = g["DATA"] / "warehouse" / "olap.sqlite"
    g["OLTP_DB"] = g["DATA"] / "oltp" / "oltp.sqlite"
    g["VECTOR"] = g["DATA"] / "vector" / "index.json"
    g["FEATURE_DIR"] = g["DATA"] / "feature_store"
    g["QUARANTINE"] = g["DATA"] / "quarantine"
    g["LOGS"] = g["DATA"] / "logs"
    g["EVENTS"] = g["DATA"] / "events"
    g["VERSIONS"] = g["DATA"] / "versions"
    g["OUTPUTS"] = g["DATA"] / "outputs"


def set_root(root: str | Path) -> None:
    _derive(Path(root))


_derive(Path(os.environ.get("LDP_ROOT", Path(__file__).resolve().parent.parent)))
