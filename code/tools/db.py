"""Read-only access to the challenge SQLite databases.

All tables are small (< 5k rows each), so each table is loaded once into memory
and indexed. This keeps lookups fast and thread-safe for the batch runner.
Connections are opened in SQLite read-only URI mode so the dataset can never be
modified by the agent.
"""

from __future__ import annotations

import os
import sqlite3
import threading
from collections import defaultdict
from functools import lru_cache
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
DATASET_DIR = Path(os.environ.get("DATASET_DIR", REPO_ROOT / "dataset")).resolve()

# db file stem -> table name
DB_TABLES: dict[str, str] = {
    "case_scopes": "case_scopes",
    "ad_limits": "ad_limits",
    "ads": "ads",
    "delivery_report": "delivery_report",
    "outcome_reports": "outcome_reports",
    "secondary_reports": "secondary_reports",
    "ab_tests": "ab_tests",
    "video_segment_metrics": "video_segment_metrics",
}

_lock = threading.RLock()


def get_connection(db_name: str) -> sqlite3.Connection:
    """Open a read-only connection to ``dataset/<db_name>.sqlite``."""
    stem = db_name[:-7] if db_name.endswith(".sqlite") else db_name
    if stem not in DB_TABLES:
        raise ValueError(f"Unknown database: {db_name}")
    path = DATASET_DIR / f"{stem}.sqlite"
    if not path.exists():
        raise FileNotFoundError(path)
    conn = sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    return conn


def _date(value: str | None) -> str | None:
    """Normalize a date/datetime string to ``YYYY-MM-DD`` (None stays None)."""
    if value is None:
        return None
    text = str(value).strip()
    return text[:10] if text else None


def is_on_or_before(date_str: str | None, as_of: str) -> bool:
    """True when ``date_str`` is a real date on or before ``as_of``.

    A missing date is never treated as visible.
    """
    d = _date(date_str)
    cutoff = _date(as_of)
    if d is None or cutoff is None:
        return False
    return d <= cutoff


def is_after(date_str: str | None, as_of: str) -> bool:
    """True when ``date_str`` is a real date strictly after ``as_of``."""
    d = _date(date_str)
    cutoff = _date(as_of)
    return d is not None and cutoff is not None and d > cutoff


@lru_cache(maxsize=None)
def load_table(db_name: str) -> tuple[dict[str, Any], ...]:
    """Load a whole table as an immutable tuple of row dicts (cached)."""
    with _lock:
        conn = get_connection(db_name)
        try:
            rows = conn.execute(f"SELECT * FROM {DB_TABLES[db_name]}").fetchall()
        finally:
            conn.close()
    return tuple(dict(r) for r in rows)


class _Index:
    """Lazy secondary indexes over the in-memory tables."""

    def __init__(self) -> None:
        self._built = False

    def build(self) -> None:
        if self._built:
            return
        with _lock:
            if self._built:
                return
            self.scope_by_id = {r["scope_id"]: r for r in load_table("case_scopes")}
            self.scopes_by_case: dict[str, list[dict]] = defaultdict(list)
            for r in load_table("case_scopes"):
                self.scopes_by_case[r["case_id"]].append(r)

            self.ad_by_id = {r["ad_id"]: r for r in load_table("ads")}
            self.ads_by_campaign: dict[str, list[dict]] = defaultdict(list)
            for r in load_table("ads"):
                self.ads_by_campaign[r["campaign_id"]].append(r)

            self.delivery_by_id = {r["delivery_id"]: r for r in load_table("delivery_report")}
            self.deliveries_by_scope: dict[str, list[dict]] = defaultdict(list)
            self.deliveries_by_ad: dict[str, list[dict]] = defaultdict(list)
            for r in load_table("delivery_report"):
                self.deliveries_by_scope[r["scope_id"]].append(r)
                self.deliveries_by_ad[r["ad_id"]].append(r)

            self.limits_by_scope: dict[str, list[dict]] = defaultdict(list)
            self.limit_by_id = {}
            for r in load_table("ad_limits"):
                self.limits_by_scope[r["scope_id"]].append(r)
                self.limit_by_id[r["limit_id"]] = r

            self.outcomes_by_delivery: dict[str, list[dict]] = defaultdict(list)
            self.outcome_by_id = {}
            for r in load_table("outcome_reports"):
                self.outcomes_by_delivery[r["delivery_id"]].append(r)
                self.outcome_by_id[r["report_id"]] = r

            self.secondary_by_delivery: dict[str, list[dict]] = defaultdict(list)
            self.secondary_by_id = {}
            for r in load_table("secondary_reports"):
                self.secondary_by_delivery[r["delivery_id"]].append(r)
                self.secondary_by_id[r["report_id"]] = r

            self.ab_by_delivery: dict[str, list[dict]] = defaultdict(list)
            self.ab_by_comparison: dict[str, list[dict]] = defaultdict(list)
            for r in load_table("ab_tests"):
                self.ab_by_delivery[r["delivery_id"]].append(r)
                self.ab_by_comparison[r["comparison_id"]].append(r)

            self.segments_by_delivery: dict[str, list[dict]] = defaultdict(list)
            self.segment_by_id = {}
            for r in load_table("video_segment_metrics"):
                self.segments_by_delivery[r["delivery_id"]].append(r)
                self.segment_by_id[r["segment_report_id"]] = r
            self._built = True


INDEX = _Index()


def index() -> _Index:
    """Return the built index singleton."""
    INDEX.build()
    return INDEX


def id_num(source_id: str | None) -> int:
    """Numeric suffix of ids like ``outcome-report_1642`` (for stable tie-breaks)."""
    if not source_id:
        return -1
    tail = str(source_id).rsplit("_", 1)[-1]
    return int(tail) if tail.isdigit() else -1
