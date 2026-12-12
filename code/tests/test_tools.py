"""Phase 1A checks for briefs, comparisons, creative inspection and the verifier."""

from __future__ import annotations

import csv
import sys
from pathlib import Path

import pytest

CODE_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(CODE_DIR))

from tools.briefs import list_briefs, load_brief  # noqa: E402
from tools.comparisons import estimate_test, query_ab_tests  # noqa: E402
from tools.creative import inspect_creative  # noqa: E402
from tools.db import DATASET_DIR  # noqa: E402
from tools.performance import project_reservation, query_case_performance  # noqa: E402
from tools.verifier import plan_from_csv_row, verify_plan  # noqa: E402


def _rows(name: str) -> dict[str, dict]:
    with open(DATASET_DIR / name, encoding="utf-8", newline="") as f:
        return {r["case_id"]: r for r in csv.DictReader(f)}


REQUESTS = _rows("sample_marketing_requests.csv")
EXPECTED = _rows("sample_output.csv")
SCORED = _rows("marketing_requests.csv")


def _context(case_id: str, reqs: dict = REQUESTS) -> dict:
    r = reqs[case_id]
    ctx = query_case_performance(case_id, r["campaign_id"], r["as_of"], r)
    ctx["ab_tests"] = query_ab_tests(case_id, r["as_of"], r)
    return ctx


# --- briefs -----------------------------------------------------------------

def test_all_30_briefs_parse() -> None:
    ids = list_briefs()
    assert len(ids) == 30
    for cid in ids:
        b = load_brief(cid)
        assert b["total_budget_usd"] and b["primary_metric"] and b["qualifying_outcome"]


def test_brief_fields() -> None:
    b = load_brief("campaign_18")
    assert b["brand"] == "Amazon"
    assert b["total_budget_usd"] == 640.0 and b["testing_allowance_usd"] == 320.0


# --- comparisons ------------------------------------------------------------

def test_starbucks_boston_ab_test() -> None:
    r = REQUESTS["case_01"]
    comps = query_ab_tests("case_01", r["as_of"], r)
    comp = next(c for c in comps if c["comparison_id"] == "ab-test_01")
    arms = {a["arm_id"]: a["pooled"] for a in comp["arms"]}
    assert arms["arm_01"]["primary"]["value"] == 6.0 and arms["arm_01"]["secondary"]["value"] == 12.0
    assert arms["arm_02"]["primary"]["value"] == 9.0 and arms["arm_02"]["secondary"]["meets_limit"] is True
    assert comp["arms_meeting_secondary_limit"] == ["arm_02"]
    assert comp["equal_spend"] is True


def test_chagee_ab_outcome_difference() -> None:
    r = REQUESTS["case_32"]
    comp = next(c for c in query_ab_tests("case_32", r["as_of"], r) if c["comparison_id"] == "ab-test_32")
    outcomes = sorted(a["pooled"]["qualifying_outcomes"] for a in comp["arms"])
    assert outcomes == [12, 18]


def test_estimate_test_cost_and_deadline() -> None:
    # $22 media floor per arm, $6 one-time setup; 15 per arm at 18/day -> 1 delivery day + 2 review days.
    est = estimate_test(arm_cost_usd=22, one_time_fees_usd=6, available_for_test_usd=40,
                        sample_per_arm=15, daily_assignments_per_arm=18, available_per_arm=34,
                        review_days=2, start_date="2026-01-28", result_deadline="2026-01-30")
    assert est["estimated_cost_usd"] == 50.0
    assert est["fits_budget"] is False
    assert est["delivery_days"] == 1 and est["result_date"] == "2026-01-31"
    assert est["fits_deadline"] is False and est["sample_feasible"] is True


# --- creative ---------------------------------------------------------------

def test_inspect_video_creative_segments() -> None:
    info = inspect_creative("ad_13", case_id="case_01", as_of="2026-06-05")
    assert info["media_type"] == "video" and info["media_exists"]
    stamps = {s["segment_report_id"]: s["timestamp"] for s in info["video_segments"]}
    assert stamps["video-segment_02"] == "00:03–00:04"
    assert info["segment_highlights"]["highest_cta_rate"]["segment_report_id"] == "video-segment_02"


def test_inspect_text_only_creative() -> None:
    info = inspect_creative("ad_12")
    assert info["media_type"] is None and info["video_segments"] == []
    assert info["cta"] == "Install Now"


def test_inspect_carousel_creative() -> None:
    info = inspect_creative("ad_36")
    assert info["media_type"] == "carousel"
    assert len(info["media_paths"]) == 8
    assert info["media_exists"] is True


# --- net value projection -----------------------------------------------------

def test_project_reservation_uses_cutoff_report_and_limit_contribution() -> None:
    ctx = _context("case_59", SCORED)
    row = next(r for r in ctx["rows"] if r["ad_variant_id"] == "ad_102" and r["scope"]["scope_id"] == "scope_340")
    # outcome-report_1669 (Jul 25) is after the Jul 24 cutoff, so 220 governs.
    assert row["qualifying_outcomes"] == 220
    assert row["unit_value_usd"] == 6.30
    proj = project_reservation(row, 135)
    assert proj["projected_outcomes"] == 28  # floor(135 * 220 / 1024.2) = floor(28.998)
    assert proj["projected_net_value_usd"] == round(28 * (6.30 - 0.55) - 135, 2)


# --- verifier ---------------------------------------------------------------

@pytest.mark.parametrize("case_id", sorted(EXPECTED))
def test_sample_worked_plans_verify_clean(case_id: str) -> None:
    ok, issues = verify_plan(plan_from_csv_row(EXPECTED[case_id]), REQUESTS[case_id], _context(case_id))
    assert ok, issues
    assert not [i for i in issues if i.startswith("WARN") and "outside this case" in i], issues


def _mutated(case_id: str, **changes) -> dict:
    row = dict(EXPECTED[case_id])
    row.update(changes)
    return row


def test_verifier_flags_budget_mismatch() -> None:
    ok, issues = verify_plan(plan_from_csv_row(_mutated("case_01", unallocated_budget_usd="20")),
                             REQUESTS["case_01"], _context("case_01"))
    assert not ok and any("!= budget" in i for i in issues)


def test_verifier_flags_failed_secondary_and_cap() -> None:
    allocs = ('[{"ad_variant_id":"ad_13","scope":{"scope_id":"scope_110"},"allocation_usd":70},'
              '{"ad_variant_id":"ad_13","scope":{"scope_id":"scope_29"},"allocation_usd":110}]')
    ok, issues = verify_plan(plan_from_csv_row(_mutated("case_01", allocations_json=allocs, unallocated_budget_usd="0")),
                             REQUESTS["case_01"], _context("case_01"))
    assert not ok and any("fails secondary limit" in i for i in issues)


def test_verifier_flags_ad_limit_and_pending() -> None:
    allocs = ('[{"ad_variant_id":"ad_12","scope":{"scope_id":"scope_110"},"allocation_usd":70},'
              '{"ad_variant_id":"ad_12","scope":{"scope_id":"scope_29"},"allocation_usd":110}]')
    ok, issues = verify_plan(plan_from_csv_row(_mutated("case_01", allocations_json=allocs, unallocated_budget_usd="0")),
                             REQUESTS["case_01"], _context("case_01"))
    assert not ok
    assert any("ad-limit_01" in i for i in issues)
    assert any("secondary metric is pending" in i for i in issues)


def test_verifier_flags_ineligible_scope_and_future_citation() -> None:
    allocs = '[{"ad_variant_id":"ad_04","scope":{"scope_id":"scope_35"},"allocation_usd":50}]'
    refs = '[{"source_id":"secondary-report_09","detail":"settled later"}]'
    ok, issues = verify_plan(plan_from_csv_row(_mutated("case_02", allocations_json=allocs, unallocated_budget_usd="121",
                                                        evidence_refs_json=refs)),
                             REQUESTS["case_02"], _context("case_02"))
    assert not ok
    assert any("not eligible" in i for i in issues)
    assert any("after the as_of cutoff" in i for i in issues)


def test_verifier_flags_wrong_metric_value() -> None:
    dms = ('[{"ad_variant_id":"ad_13","scope":{"scope_id":"scope_110"},"primary":{"name":"cost_per_outcome","value":5.0,'
           '"unit":"USD","status":"confirmed"},"secondary":{"name":"seven_day_uninstall_rate","value":0,"unit":"percent",'
           '"status":"pending","operator":"<=","limit":10,"meets_limit":null}}]')
    ok, issues = verify_plan(plan_from_csv_row(_mutated("case_01", decision_metrics_json=dms)),
                             REQUESTS["case_01"], _context("case_01"))
    assert not ok
    assert any("primary.value 5.0" in i for i in issues)
    assert any("pending but has a value" in i for i in issues)


# --- smoke: every request builds context without errors ------------------------

def test_all_requests_build_context() -> None:
    for reqs in (REQUESTS, SCORED):
        for case_id in reqs:
            ctx = _context(case_id, reqs)
            assert ctx["scopes"], case_id
