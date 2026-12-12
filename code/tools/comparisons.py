"""Completed A/B comparisons and proposed-test feasibility math."""

from __future__ import annotations

import math
import re
from datetime import date, timedelta
from fractions import Fraction
from typing import Any

from .db import id_num, index, is_on_or_before
from .performance import _delivery_metrics, _pool, _req, round2, to_fraction

_POOL_OK_RE = re.compile(r"disjoint|distinct eligible|one eligible assignment per subject|mutually exclusive", re.I)
_POOL_RISK_RE = re.compile(r"overlap|same subjects|re-?used|duplicate|shared roster|not deduplicated", re.I)


def _case_delivery_ids(case_id: str, as_of: str) -> set[str]:
    idx = index()
    out = set()
    for scope in idx.scopes_by_case.get(case_id, []):
        for d in idx.deliveries_by_scope.get(scope["scope_id"], []):
            if is_on_or_before(d["delivery_date"], as_of):
                out.add(d["delivery_id"])
    return out


def query_ab_tests(case_id: str, as_of: str, request_row: dict | None = None) -> list[dict]:
    """Completed comparisons touching this case's deliveries, visible at ``as_of``.

    Each comparison lists its arms with ad, scope, the recorded design text,
    per-delivery metrics and (when ``request_row`` is given) the pooled
    primary/secondary result per arm computed with the same rules as
    ``query_case_performance``.
    """
    idx = index()
    as_of = as_of[:10]
    case_deliveries = _case_delivery_ids(case_id, as_of)
    comparison_ids = sorted(
        {a["comparison_id"] for did in case_deliveries for a in idx.ab_by_delivery.get(did, [])
         if is_on_or_before(a["reported_on"], as_of)},
        key=id_num,
    )
    req = _req(request_row) if request_row else None

    results = []
    for cid in comparison_ids:
        rows = [r for r in idx.ab_by_comparison[cid] if is_on_or_before(r["reported_on"], as_of)]
        arms: dict[str, list[dict]] = {}
        for r in sorted(rows, key=lambda r: (r["arm_id"], id_num(r["delivery_id"]))):
            arms.setdefault(r["arm_id"], []).append(r)

        arm_out = []
        for arm_id, arm_rows in arms.items():
            deliveries = [idx.delivery_by_id[r["delivery_id"]] for r in arm_rows if r["delivery_id"] in idx.delivery_by_id]
            visible_deliveries = [d for d in deliveries if is_on_or_before(d["delivery_date"], as_of)]
            text = " ".join(filter(None, [arm_rows[0]["assignment_method"], arm_rows[0]["held_fixed"]]))
            arm: dict[str, Any] = {
                "arm_id": arm_id,
                "delivery_ids": [d["delivery_id"] for d in visible_deliveries],
                "ad_ids": sorted({d["ad_id"] for d in visible_deliveries}, key=id_num),
                "scope_ids": sorted({d["scope_id"] for d in visible_deliveries}, key=id_num),
                "regions": sorted({idx.scope_by_id.get(d["scope_id"], {}).get("region") or "" for d in visible_deliveries}),
                "assignment_method": [r["assignment_method"] for r in arm_rows],
                "changed_element": arm_rows[0]["changed_element"],
                "held_fixed": arm_rows[0]["held_fixed"],
                "multi_delivery": len(visible_deliveries) > 1,
            }
            if len(visible_deliveries) > 1:
                arm["pooling_supported_hint"] = bool(_POOL_OK_RE.search(text))
                arm["pooling_risk_hint"] = bool(_POOL_RISK_RE.search(text))
            if req is not None and visible_deliveries:
                dms = [_delivery_metrics(d, req, as_of) for d in visible_deliveries]
                pooled = _pool(dms, req, as_of, req["outcome_value_usd"], req["incentive_cost_usd"])
                arm["pooled"] = {k: pooled[k] for k in ("spend_usd", "qualifying_outcomes", "primary", "secondary",
                                                        "outcome_report_ids", "secondary_report_ids",
                                                        "secondary_expected_on", "impressions", "clicks")}
                if len(dms) > 1:
                    arm["per_delivery"] = []
                    for m in dms:
                        p = _pool([m], req, as_of, req["outcome_value_usd"], req["incentive_cost_usd"])
                        arm["per_delivery"].append({"delivery_id": m["delivery"]["delivery_id"],
                                                    **{k: p[k] for k in ("spend_usd", "qualifying_outcomes",
                                                                         "primary", "secondary",
                                                                         "outcome_report_ids",
                                                                         "secondary_report_ids")}})
            arm_out.append(arm)

        comp: dict[str, Any] = {
            "comparison_id": cid,
            "source_id": cid,
            "reported_on": max(r["reported_on"] for r in rows),
            "arms": arm_out,
            "same_ad_across_arms": len({a for arm in arm_out for a in arm["ad_ids"]}) <= 1,
            "same_scope_across_arms": len({s for arm in arm_out for s in arm["scope_ids"]}) <= 1,
        }
        if req is not None and all("pooled" in a for a in arm_out) and len(arm_out) == 2:
            a, b = (x["pooled"] for x in arm_out)
            comp["equal_spend"] = a["spend_usd"] == b["spend_usd"]
            if a["qualifying_outcomes"] is not None and b["qualifying_outcomes"] is not None:
                comp["outcome_difference_b_minus_a"] = b["qualifying_outcomes"] - a["qualifying_outcomes"]
                if a["qualifying_outcomes"]:
                    comp["outcome_lift_b_vs_a_pct"] = round2(
                        Fraction(b["qualifying_outcomes"] - a["qualifying_outcomes"], a["qualifying_outcomes"]) * 100)
            comp["arms_meeting_secondary_limit"] = [x["arm_id"] for x in arm_out if x["pooled"]["secondary"]["meets_limit"] is True]
            comp["arms_with_pending_results"] = [x["arm_id"] for x in arm_out
                                                 if "pending" in (x["pooled"]["primary"]["status"], x["pooled"]["secondary"]["status"])]
        results.append(comp)
    return results


def _parse_date(value: str | date) -> date:
    return value if isinstance(value, date) else date.fromisoformat(str(value)[:10])


def estimate_test(
    *,
    arm_cost_usd: float | list[float],
    n_arms: int = 2,
    one_time_fees_usd: float = 0.0,
    available_for_test_usd: float | None = None,
    sample_per_arm: int | None = None,
    daily_assignments_per_arm: int | None = None,
    available_per_arm: int | None = None,
    delivery_days: int | None = None,
    review_days: int = 0,
    start_date: str | None = None,
    result_deadline: str | None = None,
) -> dict:
    """Deterministic proposed-test feasibility.

    - cost = sum of arm media costs (``arm_cost_usd`` per arm, or a list) + one-time fees.
    - delivery days = ``delivery_days`` or ceil(sample_per_arm / daily_assignments_per_arm).
    - result date = start date (day zero) + full delivery days + full review days.
    """
    costs = [float(c) for c in arm_cost_usd] if isinstance(arm_cost_usd, list) else [float(arm_cost_usd)] * n_arms
    total = sum(to_fraction(c) for c in costs) + to_fraction(one_time_fees_usd)
    out: dict[str, Any] = {"estimated_cost_usd": round2(total), "arm_costs_usd": costs,
                           "one_time_fees_usd": float(one_time_fees_usd)}
    if available_for_test_usd is not None:
        out["available_for_test_usd"] = float(available_for_test_usd)
        out["fits_budget"] = total <= to_fraction(available_for_test_usd)

    if sample_per_arm is not None and available_per_arm is not None:
        out["sample_feasible"] = sample_per_arm <= available_per_arm
    days = delivery_days
    if days is None and sample_per_arm is not None and daily_assignments_per_arm:
        days = math.ceil(sample_per_arm / daily_assignments_per_arm)
    if days is not None:
        out["delivery_days"] = days
        out["review_days"] = review_days
    if start_date and days is not None:
        result = _parse_date(start_date) + timedelta(days=days + review_days)
        out["start_date"] = str(_parse_date(start_date))
        out["result_date"] = result.isoformat()
        if result_deadline:
            out["result_deadline"] = str(_parse_date(result_deadline))
            out["fits_deadline"] = result <= _parse_date(result_deadline)
    return out
