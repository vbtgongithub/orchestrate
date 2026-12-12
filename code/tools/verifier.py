"""Deterministic plan verifier.

``verify_plan`` checks a ``CampaignPlan`` against the request and the
cutoff-filtered case context from ``query_case_performance``. Each issue is a
string prefixed with ``ERROR`` (the plan breaks a hard rule) or ``WARN``
(worth a critic look). The plan passes when there are no ERROR issues.
"""

from __future__ import annotations

import json
import sys
from collections import defaultdict
from functools import lru_cache
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from agent.schemas import CampaignPlan  # noqa: E402

from .db import index  # noqa: E402

TOL = 0.01
JSON_COLUMNS = ("allocations_json", "decision_metrics_json", "creative_recommendations_json",
                "comparisons_json", "evidence_refs_json")


@lru_cache(maxsize=1)
def _all_known_ids() -> frozenset[str]:
    idx = index()
    ids: set[str] = set()
    ids.update(idx.scope_by_id)
    ids.update(idx.ad_by_id)
    ids.update(idx.delivery_by_id)
    ids.update(idx.limit_by_id)
    ids.update(idx.outcome_by_id)
    ids.update(idx.secondary_by_id)
    ids.update(idx.ab_by_comparison)
    ids.update(idx.segment_by_id)
    return frozenset(ids)


def plan_from_csv_row(row: dict[str, Any]) -> CampaignPlan:
    """Build a ``CampaignPlan`` from an output.csv-shaped row (JSON cells as strings)."""
    data: dict[str, Any] = {"case_id": row["case_id"], "rationale": row.get("rationale") or ""}
    for col in JSON_COLUMNS:
        val = row.get(col)
        data[col] = json.loads(val) if isinstance(val, str) and val.strip() else (val or [])
    data["unallocated_budget_usd"] = float(row["unallocated_budget_usd"])
    return CampaignPlan.model_validate(data)


def _f(x: Any) -> float | None:
    return None if x is None or x == "" else float(x)


def _close(a: Any, b: Any, tol: float = 0.006) -> bool:
    if a is None or b is None:
        return a is None and b is None
    return abs(float(a) - float(b)) <= tol


def verify_plan(plan: CampaignPlan, request_row: dict, case_context: dict) -> tuple[bool, list[str]]:
    """Return ``(passed, issues)`` for one plan.

    ``case_context`` is the dict returned by ``query_case_performance`` for
    the same request. Optional key ``ab_tests`` (from ``query_ab_tests``) is
    used to check analyzed comparisons.
    """
    issues: list[str] = []
    err = lambda m: issues.append(f"ERROR {m}")  # noqa: E731
    warn = lambda m: issues.append(f"WARN {m}")  # noqa: E731

    case_id = request_row["case_id"]
    budget = float(request_row["budget_usd"])
    rows = {(r["ad_variant_id"], r["scope"]["scope_id"]): r for r in case_context.get("rows", [])}
    scopes = {s["scope_id"]: s for s in case_context.get("scopes", [])}
    visible = set(case_context.get("visible_source_ids", []))
    hidden = {i for ids in case_context.get("excluded_after_cutoff", {}).values() for i in ids}
    known = _all_known_ids()
    idx = index()

    # --- identity and budget ---------------------------------------------
    if plan.case_id != case_id:
        err(f"case_id {plan.case_id} does not match request {case_id}")
    total = sum(a.allocation_usd for a in plan.allocations_json)
    if plan.unallocated_budget_usd < -TOL:
        err(f"unallocated_budget_usd is negative ({plan.unallocated_budget_usd})")
    if abs(total + plan.unallocated_budget_usd - budget) > TOL:
        err(f"allocations ({total:g}) + unallocated ({plan.unallocated_budget_usd:g}) != budget ({budget:g})")
    if not plan.rationale.strip():
        err("rationale is empty")

    # --- allocations -------------------------------------------------------
    per_scope: dict[str, float] = defaultdict(float)
    seen: set[tuple[str, str]] = set()
    for a in plan.allocations_json:
        sid, ad_id = a.scope.scope_id, a.ad_variant_id
        key = (ad_id, sid)
        if key in seen:
            warn(f"duplicate allocation for {ad_id} in {sid}")
        seen.add(key)
        if a.allocation_usd <= 0:
            warn(f"zero allocation listed for {ad_id} in {sid}")
        per_scope[sid] += a.allocation_usd

        scope = scopes.get(sid)
        if scope is None:
            err(f"{sid} is not a scope of {case_id}")
            continue
        if scope.get("eligible") != 1:
            err(f"{sid} is not eligible (eligible={scope.get('eligible')})")
        if scope.get("max_spend_usd") is not None and float(scope["max_spend_usd"]) <= 0:
            err(f"{sid} spend cap is $0")

        ad = idx.ad_by_id.get(ad_id)
        if ad is None:
            err(f"unknown ad {ad_id}")
        elif ad["ad_source"] != "campaign" or ad["campaign_id"] != request_row["campaign_id"]:
            err(f"{ad_id} is not a campaign ad for {request_row['campaign_id']}")

        lim = (scope.get("ad_limits", {}).get(ad_id) or {}).get("active")
        if lim is not None and a.allocation_usd > float(lim["max_spend_usd"]) + TOL:
            err(f"{ad_id} in {sid}: ${a.allocation_usd:g} exceeds {lim['limit_id']} cap ${lim['max_spend_usd']:g}")

        row = rows.get(key)
        if row is None:
            warn(f"{ad_id} in {sid} has no delivery evidence visible at cutoff")
            continue
        sec = row["secondary"]
        if sec["meets_limit"] is False:
            err(f"{ad_id} in {sid} funded but fails secondary limit ({sec['value']}% {sec['operator']} {sec['limit']}%)")
        elif sec["meets_limit"] is None:
            err(f"{ad_id} in {sid} funded but secondary metric is {sec['status']}")
        if row["primary"]["status"] in ("pending", "unavailable"):
            err(f"{ad_id} in {sid} funded but primary metric is {row['primary']['status']}")

    for sid, amt in per_scope.items():
        cap = (scopes.get(sid) or {}).get("max_spend_usd")
        if cap is not None and amt > float(cap) + TOL:
            err(f"{sid} total ${amt:g} exceeds scope cap ${float(cap):g}")

    # --- decision metrics -------------------------------------------------
    for dm in plan.decision_metrics_json:
        key = (dm.ad_variant_id, dm.scope.scope_id)
        if dm.secondary.operator != request_row["secondary_operator"].strip() or not _close(dm.secondary.limit, request_row["secondary_limit_pct"]):
            err(f"{key} secondary operator/limit differs from request")
        if dm.secondary.name != request_row["secondary_metric"]:
            warn(f"{key} secondary name {dm.secondary.name} differs from request metric {request_row['secondary_metric']}")
        if dm.primary.status in ("pending", "unavailable") and dm.primary.value is not None:
            err(f"{key} primary is {dm.primary.status} but has a value")
        if dm.secondary.status in ("pending", "unavailable") and (dm.secondary.value is not None or dm.secondary.meets_limit is not None):
            err(f"{key} secondary is {dm.secondary.status} but has a value or meets_limit")
        row = rows.get(key)
        if row is None:
            warn(f"{key} in decision_metrics has no matching case row (peer or projected?)")
            continue
        if dm.primary.status == "projected" or dm.secondary.status == "projected":
            continue
        for part, got, exp in (("primary", dm.primary, row["primary"]), ("secondary", dm.secondary, row["secondary"])):
            if got.status != exp["status"]:
                err(f"{key} {part}.status {got.status} but evidence says {exp['status']}")
            if not _close(got.value, exp["value"]):
                err(f"{key} {part}.value {got.value} but evidence says {exp['value']}")
        if dm.secondary.meets_limit != row["secondary"]["meets_limit"]:
            err(f"{key} secondary.meets_limit {dm.secondary.meets_limit} but evidence says {row['secondary']['meets_limit']}")
        if dm.spend_usd is not None and not _close(dm.spend_usd, row["spend_usd"]):
            err(f"{key} spend_usd {dm.spend_usd} but evidence says {row['spend_usd']}")
        if dm.qualifying_outcomes is not None and dm.qualifying_outcomes != row["qualifying_outcomes"]:
            err(f"{key} qualifying_outcomes {dm.qualifying_outcomes} but evidence says {row['qualifying_outcomes']}")

    # --- citations ----------------------------------------------------------
    def check_source(sid: str | None, where: str) -> None:
        if not sid:
            return
        if sid in hidden:
            err(f"{where} cites {sid}, which is reported after the as_of cutoff")
        elif sid in visible or sid in scopes:
            return
        elif sid in known:
            warn(f"{where} cites {sid}, which is outside this case's evidence")
        elif not sid.startswith(("campaign_", "media/", "case_")):
            warn(f"{where} cites unknown source {sid}")

    for ref in plan.evidence_refs_json:
        check_source(ref.source_id, "evidence_refs_json")
    for cr in plan.creative_recommendations_json:
        check_source(cr.source_id, "creative_recommendations_json")

    # --- comparisons --------------------------------------------------------
    ab_ids = {c["comparison_id"]: c for c in case_context.get("ab_tests", [])}
    unallocated = plan.unallocated_budget_usd
    for cp in plan.comparisons_json:
        if cp.status == "analyzed":
            if cp.comparison_id in hidden or (cp.comparison_id in known and cp.comparison_id not in visible and cp.comparison_id not in ab_ids):
                err(f"analyzed comparison {cp.comparison_id} is not visible for this case at cutoff")
            elif cp.comparison_id not in known:
                err(f"analyzed comparison {cp.comparison_id} does not exist")
            comp = ab_ids.get(cp.comparison_id)
            if comp:
                arm_ids = {a["arm_id"] for a in comp["arms"]}
                missing = [a for a in cp.arms if a not in arm_ids]
                if missing:
                    warn(f"{cp.comparison_id} lists arms {missing} not recorded in the test")
        if not cp.arms or not cp.varied or not cp.held_fixed:
            warn(f"{cp.status} comparison has an empty arms/varied/held_fixed list")
        if cp.estimated_cost_usd is not None and cp.available_for_test_usd is not None:
            fits = cp.estimated_cost_usd <= cp.available_for_test_usd + 1e-9
            if cp.fits_budget is not None and cp.fits_budget != fits:
                err(f"proposed test fits_budget={cp.fits_budget} but ${cp.estimated_cost_usd:g} vs ${cp.available_for_test_usd:g} available")
            if cp.available_for_test_usd > unallocated + TOL:
                warn(f"available_for_test_usd ${cp.available_for_test_usd:g} exceeds unallocated budget ${unallocated:g}")

    passed = not any(i.startswith("ERROR") for i in issues)
    return passed, issues
