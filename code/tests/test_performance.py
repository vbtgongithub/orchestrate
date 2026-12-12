"""Phase 1A checks: computed metrics must match every decision_metrics_json
entry in dataset/sample_output.csv (all 37 worked plans)."""

from __future__ import annotations

import csv
import json
import sys
from pathlib import Path

import pytest

CODE_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(CODE_DIR))

from tools.db import DATASET_DIR  # noqa: E402
from tools.performance import format_window, query_case_performance  # noqa: E402


def _rows(name: str) -> dict[str, dict]:
    with open(DATASET_DIR / name, encoding="utf-8", newline="") as f:
        return {r["case_id"]: r for r in csv.DictReader(f)}


REQUESTS = _rows("sample_marketing_requests.csv")
EXPECTED = _rows("sample_output.csv")


def _close(a, b) -> bool:
    if a is None or b is None:
        return a is b
    return abs(float(a) - float(b)) < 0.006


def compare_case(case_id: str) -> list[str]:
    req = REQUESTS[case_id]
    perf = query_case_performance(case_id, req["campaign_id"], req["as_of"], req)
    got = {(r["ad_variant_id"], r["scope"]["scope_id"]): r for r in perf["rows"]}
    problems = []
    for exp in json.loads(EXPECTED[case_id]["decision_metrics_json"]):
        key = (exp["ad_variant_id"], exp["scope"]["scope_id"])
        row = got.get(key)
        if row is None:
            problems.append(f"{key}: missing row")
            continue
        for part in ("primary", "secondary"):
            for field in ("value", "status", "meets_limit"):
                if field not in exp[part]:
                    continue
                e, g = exp[part][field], row[part].get(field)
                ok = _close(e, g) if field == "value" else e == g
                if not ok:
                    problems.append(f"{key} {part}.{field}: expected {e!r} got {g!r}")
        if "spend_usd" in exp and not _close(exp["spend_usd"], row["spend_usd"]):
            problems.append(f"{key} spend_usd: expected {exp['spend_usd']} got {row['spend_usd']}")
        if "qualifying_outcomes" in exp and exp["qualifying_outcomes"] != row["qualifying_outcomes"]:
            problems.append(f"{key} qualifying_outcomes: expected {exp['qualifying_outcomes']} got {row['qualifying_outcomes']}")
    return problems


@pytest.mark.parametrize("case_id", sorted(REQUESTS))
def test_decision_metrics_match_sample(case_id: str) -> None:
    assert compare_case(case_id) == []


def test_cutoff_excludes_future_secondary_report() -> None:
    req = REQUESTS["case_01"]
    perf = query_case_performance("case_01", req["campaign_id"], req["as_of"], req)
    assert "secondary-report_05" in perf["excluded_after_cutoff"]["secondary_reports"]
    assert "secondary-report_05" not in perf["visible_source_ids"]
    row = next(r for r in perf["rows"] if r["ad_variant_id"] == "ad_12" and r["scope"]["scope_id"] == "scope_29")
    assert row["secondary"]["status"] == "pending"
    assert row["secondary"]["value"] is None and row["secondary"]["meets_limit"] is None
    assert row["secondary_expected_on"] == "2026-06-08"
    assert row["secondary_settles_by_deadline"] is False


def test_ad_limit_caps_fundable_amount() -> None:
    req = REQUESTS["case_01"]
    perf = query_case_performance("case_01", req["campaign_id"], req["as_of"], req)
    row = next(r for r in perf["rows"] if r["ad_variant_id"] == "ad_12" and r["scope"]["scope_id"] == "scope_110")
    assert row["max_fundable_usd"] == 55.0
    assert row["fundable"] is True


def test_closed_scope_not_fundable() -> None:
    req = REQUESTS["case_03"]
    perf = query_case_performance("case_03", req["campaign_id"], req["as_of"], req)
    scope = next(s for s in perf["scopes"] if s["scope_id"] == "scope_115")
    assert scope["bookable"] is False
    row = next(r for r in perf["rows"] if r["ad_variant_id"] == "ad_08" and r["scope"]["scope_id"] == "scope_76")
    # 23 reviewed orders at a 6% limit tolerate at most 1 late order.
    assert row["secondary"]["denominator"] == 23
    assert row["secondary"]["max_numerator_within_limit"] == 1


def test_format_window() -> None:
    assert format_window(3000, 4000) == "00:03–00:04"
    assert format_window(4000, 7800) == "00:04–00:07.8"
