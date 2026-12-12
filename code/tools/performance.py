"""Deterministic case evidence and metric computation.

``query_case_performance`` gathers every record for one request that is visible
at ``as_of``, picks the governing outcome and secondary report per delivery,
pools deliveries per (ad, scope), and computes the primary metric and the
secondary limit check in exact arithmetic. The LLM never does raw math.

Report selection rules (derived from the sample worked plans and dataset audit):
- A record is visible only when its ``reported_on`` / ``delivery_date`` is on
  or before ``as_of``.
- Per delivery and event/metric, the latest visible report governs
  (ties broken by report number). Dashboard placeholders, operational
  exports, and rolling snapshots are ignored when an authoritative report for
  the same event exists.
- A governing report with a null count or ``settles_on > as_of`` is
  ``pending``: value and ``meets_limit`` are null, never 0.
"""

from __future__ import annotations

import math
import re
from fractions import Fraction
from typing import Any

from .db import id_num, index, is_after, is_on_or_before

NON_AUTHORITATIVE_RE = re.compile(r"dashboard|placeholder|export|rolling|at refresh time", re.I)
PARTIAL_RE = re.compile(r"incomplete|partial", re.I)
_Q_UNIT_VALUE_RE = re.compile(r"\$(\d+(?:\.\d+)?)\s*(?:per qualifying \w+\s*)?for\s+(ad_\d+)", re.I)
_LIMIT_CONTRIB_RE = re.compile(r"[Cc]ontribution (?:is |of )?\$(\d+(?:\.\d+)?)")


# ----------------------------------------------------------------------------
# Exact arithmetic helpers
# ----------------------------------------------------------------------------

def to_fraction(x: Any) -> Fraction:
    return x if isinstance(x, Fraction) else Fraction(str(x))


def round2(x: Any) -> float:
    """Round to 2 decimals with Python's float ``round`` (half-to-even).

    The worked sample plans use this convention (e.g. 3.125 -> 3.12), so the
    exact value is converted to float first and then rounded.
    """
    return round(float(to_fraction(x)), 2)


def _num(x: Any) -> float | None:
    if x is None or (isinstance(x, str) and not x.strip()):
        return None
    return float(x)


def compare(value: Fraction, operator: str, limit: Fraction) -> bool:
    if operator == "<=":
        return value <= limit
    if operator == ">=":
        return value >= limit
    if operator == "<":
        return value < limit
    if operator == ">":
        return value > limit
    if operator == "==":
        return value == limit
    raise ValueError(f"Unsupported operator {operator}")


def rate_meets_limit(numerator: int, denominator: int, operator: str, limit_pct: float) -> bool:
    """Exact check of ``numerator/denominator*100 <op> limit_pct``."""
    return compare(Fraction(numerator * 100, denominator), operator, to_fraction(limit_pct))


def numerator_bound(denominator: int, operator: str, limit_pct: float) -> dict:
    """Largest (for <=, <) or smallest (for >=, >) numerator that meets the limit."""
    lim = to_fraction(limit_pct)
    exact = lim * denominator / 100
    if operator == "<=":
        return {"max_numerator_within_limit": math.floor(exact)}
    if operator == "<":
        n = math.ceil(exact) - 1
        return {"max_numerator_within_limit": max(n, -1)}
    if operator == ">=":
        return {"min_numerator_within_limit": math.ceil(exact)}
    if operator == ">":
        return {"min_numerator_within_limit": math.floor(exact) + 1}
    return {}


def format_ms(ms: int | None) -> str | None:
    """Format milliseconds as ``MM:SS`` or ``MM:SS.s`` (e.g. 7800 -> 00:07.8)."""
    if ms is None:
        return None
    total_s, rem_ms = divmod(int(ms), 1000)
    m, s = divmod(total_s, 60)
    if rem_ms == 0:
        return f"{m:02d}:{s:02d}"
    frac = f"{rem_ms / 1000:.3f}".split(".")[1].rstrip("0")
    return f"{m:02d}:{s:02d}.{frac}"


def format_window(start_ms: int | None, end_ms: int | None) -> str:
    return f"{format_ms(start_ms)}–{format_ms(end_ms)}"


# ----------------------------------------------------------------------------
# Report selection
# ----------------------------------------------------------------------------

def _latest(rows: list[dict], date_key: str = "reported_on", id_key: str = "report_id") -> dict | None:
    if not rows:
        return None
    return max(rows, key=lambda r: (r[date_key] or "", id_num(r[id_key])))


def select_outcome_report(reports: list[dict], event: str, as_of: str) -> tuple[dict | None, list[dict], list[dict]]:
    """Return (governing report, visible same-event reports, hidden same-event reports)."""
    same = [r for r in reports if r["event"] == event]
    visible = [r for r in same if is_on_or_before(r["reported_on"], as_of)]
    hidden = [r for r in same if not is_on_or_before(r["reported_on"], as_of)]
    authoritative = [r for r in visible if not NON_AUTHORITATIVE_RE.search(r["measurement_definition"] or "")]
    return _latest(authoritative or visible), visible, hidden


def outcome_status(report: dict | None, as_of: str) -> str:
    if report is None:
        return "unavailable"
    if is_after(report["settles_on"], as_of):
        return "pending"
    if report["count"] is None:
        return "pending" if report["settles_on"] else "unavailable"
    if PARTIAL_RE.search(report["measurement_definition"] or ""):
        return "partial_window"
    return "confirmed"


def select_secondary_report(reports: list[dict], metric: str, as_of: str) -> tuple[dict | None, list[dict], list[dict]]:
    same = [r for r in reports if r["metric"] == metric]
    visible = [r for r in same if is_on_or_before(r["reported_on"], as_of)]
    hidden = [r for r in same if not is_on_or_before(r["reported_on"], as_of)]
    return _latest(visible), visible, hidden


def secondary_status(report: dict | None, as_of: str) -> str:
    if report is None:
        return "unavailable"
    if is_after(report["settles_on"], as_of) or report["numerator"] is None:
        return "pending" if (report["settles_on"] or report["numerator"] is None) else "unavailable"
    if not report["denominator"]:
        return "unavailable"
    return "confirmed"


def active_ad_limits(scope_id: str, as_of: str) -> dict[str, dict]:
    """Per ad: active limit (latest effective by cutoff), upcoming and superseded limits."""
    out: dict[str, dict] = {}
    for lim in index().limits_by_scope.get(scope_id, []):
        if not is_on_or_before(lim["reported_on"], as_of):
            continue
        slot = out.setdefault(lim["ad_id"], {"active": None, "upcoming": [], "superseded": []})
        if is_on_or_before(lim["effective_on"], as_of):
            cur = slot["active"]
            key = (lim["effective_on"], lim["reported_on"], id_num(lim["limit_id"]))
            if cur is None or key > (cur["effective_on"], cur["reported_on"], id_num(cur["limit_id"])):
                if cur is not None:
                    slot["superseded"].append(cur)
                slot["active"] = lim
            else:
                slot["superseded"].append(lim)
        else:
            slot["upcoming"].append(lim)
    return out


# ----------------------------------------------------------------------------
# Unit value (net_value) resolution
# ----------------------------------------------------------------------------

def parse_unit_value_overrides(question: str) -> dict[str, float]:
    """Extract per-ad values such as "$22 per qualifying unit for ad_09 and $25 for ad_11"."""
    return {ad: float(v) for v, ad in _Q_UNIT_VALUE_RE.findall(question or "")}


_RESERVATION_RE = re.compile(r"full \$(\d+(?:\.\d+)?) booking", re.I)


def _reservation_price(limit: dict | None) -> float | None:
    """Full-booking price stated in a signed ad-limit reason, if any."""
    if not limit:
        return None
    m = _RESERVATION_RE.search(limit.get("reason") or "")
    return float(m.group(1)) if m else None


def contribution_from_limit(limit: dict | None) -> float | None:
    if not limit:
        return None
    m = _LIMIT_CONTRIB_RE.search(limit.get("reason") or "")
    return float(m.group(1)) if m else None


# ----------------------------------------------------------------------------
# Metric computation
# ----------------------------------------------------------------------------

def _delivery_metrics(d: dict, req: dict, as_of: str) -> dict:
    idx = index()
    outs = idx.outcomes_by_delivery.get(d["delivery_id"], [])
    gov, vis, hid = select_outcome_report(outs, req["success_event"], as_of)
    status = outcome_status(gov, as_of)

    funnel: dict[str, Any] = {}
    for ev in sorted({o["event"] for o in outs if o["event"] != req["success_event"]}):
        g, _, _ = select_outcome_report(outs, ev, as_of)
        if g is not None:
            funnel[ev] = {"count": g["count"], "report_id": g["report_id"], "stage": g["stage"],
                          "measurement_definition": g["measurement_definition"]}

    secs = idx.secondary_by_delivery.get(d["delivery_id"], [])
    sgov, svis, shid = select_secondary_report(secs, req["secondary_metric"], as_of)
    sstatus = secondary_status(sgov, as_of)

    return {
        "delivery": d,
        "outcome_report": gov,
        "outcome_status": status,
        "outcome_visible_ids": [r["report_id"] for r in vis],
        "outcome_hidden_ids": [r["report_id"] for r in hid],
        "funnel": funnel,
        "secondary_report": sgov,
        "secondary_status": sstatus,
        "secondary_visible_ids": [r["report_id"] for r in svis],
        "secondary_hidden_ids": [r["report_id"] for r in shid],
        "ab": [a for a in idx.ab_by_delivery.get(d["delivery_id"], []) if is_on_or_before(a["reported_on"], as_of)],
        "segments": [s for s in idx.segments_by_delivery.get(d["delivery_id"], []) if is_on_or_before(s["reported_on"], as_of)],
    }


def _primary(objective: str, spend: Fraction, outcomes: int | None, ostatus: str,
             unit_value: float | None, incentive: float) -> dict:
    name = objective
    unit = "count" if objective == "max_confirmed_outcomes" else "USD"
    if outcomes is None or ostatus in ("pending", "unavailable"):
        return {"name": name, "value": None, "unit": unit, "status": ostatus if ostatus != "confirmed" else "unavailable"}
    if objective == "cost_per_outcome":
        if outcomes == 0:
            return {"name": name, "value": None, "unit": unit, "status": "unavailable"}
        return {"name": name, "value": round2(spend / outcomes), "unit": unit, "status": ostatus}
    if objective == "max_confirmed_outcomes":
        return {"name": name, "value": outcomes, "unit": unit, "status": ostatus}
    if objective == "net_value":
        if unit_value is None:
            return {"name": name, "value": None, "unit": unit, "status": "unavailable"}
        val = outcomes * (to_fraction(unit_value) - to_fraction(incentive)) - spend
        return {"name": name, "value": round2(val), "unit": unit, "status": ostatus}
    raise ValueError(f"Unknown objective {objective}")


def _secondary(req: dict, num: int | None, den: int | None, status: str) -> dict:
    op = req["secondary_operator"]
    limit = float(req["secondary_limit_pct"])
    out = {"name": req["secondary_metric"], "value": None, "unit": "percent", "status": status,
           "operator": op, "limit": limit, "meets_limit": None, "numerator": num, "denominator": den}
    if status == "confirmed" and num is not None and den:
        out["value"] = round2(Fraction(num * 100, den))
        out["meets_limit"] = rate_meets_limit(num, den, op, limit)
        out.update(numerator_bound(den, op, limit))
    return out


def _pool(dms: list[dict], req: dict, as_of: str, unit_value: float | None, incentive: float) -> dict:
    """Pool one or more deliveries of the same (ad, scope) into one metric row."""
    deliveries = [m["delivery"] for m in dms]
    spend = sum((to_fraction(d["spend_usd"]) for d in deliveries), Fraction(0))

    ostatuses = [m["outcome_status"] for m in dms]
    if all(s in ("confirmed", "partial_window") for s in ostatuses):
        outcomes = sum(m["outcome_report"]["count"] for m in dms)
        ostatus = "partial_window" if "partial_window" in ostatuses else "confirmed"
    else:
        outcomes = None
        ostatus = "pending" if "pending" in ostatuses else "unavailable"

    sstatuses = [m["secondary_status"] for m in dms]
    srep = [m["secondary_report"] for m in dms]
    if all(s == "confirmed" for s in sstatuses):
        num = sum(r["numerator"] for r in srep)
        den = sum(r["denominator"] for r in srep)
        sstatus = "confirmed"
    else:
        num = None
        den = sum(r["denominator"] for r in srep if r and r["denominator"] is not None) if all(srep) else None
        sstatus = "pending" if "pending" in sstatuses else "unavailable"

    def _sum(key: str) -> int | None:
        vals = [d[key] for d in deliveries if d[key] is not None]
        return sum(vals) if vals else None

    impressions, clicks = _sum("impressions"), _sum("clicks")
    expected = [r["settles_on"] for r in srep if r and is_after(r["settles_on"], as_of)]
    secondary_expected_on = max(expected) if expected else None
    o_expected = [m["outcome_report"]["settles_on"] for m in dms
                  if m["outcome_report"] and is_after(m["outcome_report"]["settles_on"], as_of)]
    deadline = req.get("decision_deadline") or None

    return {
        "spend_usd": float(spend),
        "qualifying_outcomes": outcomes,
        "primary": _primary(req["objective"], spend, outcomes, ostatus, unit_value, incentive),
        "secondary": _secondary(req, num, den, sstatus),
        "secondary_window_days": sorted({r["window_days"] for r in srep if r and r["window_days"] is not None}),
        "secondary_expected_on": secondary_expected_on,
        "secondary_settles_by_deadline": (secondary_expected_on <= deadline) if (secondary_expected_on and deadline) else None,
        "outcome_expected_on": max(o_expected) if o_expected else None,
        "delivery_ids": [d["delivery_id"] for d in deliveries],
        "delivery_dates": [d["delivery_date"] for d in deliveries],
        "impressions": impressions,
        "clicks": clicks,
        "interactions": _sum("interactions"),
        "video_starts": _sum("video_starts"),
        "ctr_pct": round2(Fraction(clicks * 100, impressions)) if impressions and clicks is not None else None,
        "funnel": [m["funnel"] for m in dms] if len(dms) > 1 else dms[0]["funnel"],
        "outcome_report_ids": [m["outcome_report"]["report_id"] for m in dms if m["outcome_report"]],
        "outcome_definitions": [m["outcome_report"]["measurement_definition"] for m in dms
                                if m["outcome_report"] and m["outcome_report"]["measurement_definition"]],
        "outcome_superseded_ids": [rid for m in dms for rid in m["outcome_visible_ids"]
                                   if not m["outcome_report"] or rid != m["outcome_report"]["report_id"]],
        "outcome_hidden_after_cutoff_ids": [rid for m in dms for rid in m["outcome_hidden_ids"]],
        "secondary_report_ids": [r["report_id"] for r in srep if r],
        "secondary_superseded_ids": [rid for m in dms for rid in m["secondary_visible_ids"]
                                     if not m["secondary_report"] or rid != m["secondary_report"]["report_id"]],
        "secondary_hidden_after_cutoff_ids": [rid for m in dms for rid in m["secondary_hidden_ids"]],
        "ab_comparison_ids": sorted({a["comparison_id"] for m in dms for a in m["ab"]}),
        "video_segment_ids": [s["segment_report_id"] for m in dms for s in m["segments"]],
    }


def _scope_view(scope: dict) -> dict:
    keys = ("scope_id", "country", "region", "audience", "platform", "channel", "device", "os",
            "language", "age_band", "eligible", "max_spend_usd")
    return {k: scope.get(k) for k in keys}


def _scope_block_reasons(scope: dict) -> list[str]:
    reasons = []
    if scope.get("eligible") != 1:
        reasons.append("scope not eligible" if scope.get("eligible") == 0 else "scope eligibility unknown")
    if scope.get("max_spend_usd") is not None and float(scope["max_spend_usd"]) <= 0:
        reasons.append("scope spend cap is $0 (closed/exhausted)")
    return reasons


def _req(request_row: dict) -> dict:
    return {
        "objective": (request_row.get("objective") or "").strip(),
        "success_event": (request_row.get("success_event") or "").strip(),
        "secondary_metric": (request_row.get("secondary_metric") or "").strip(),
        "secondary_operator": (request_row.get("secondary_operator") or "<=").strip(),
        "secondary_limit_pct": float(request_row.get("secondary_limit_pct") or 0),
        "decision_deadline": (request_row.get("decision_deadline") or "").strip() or None,
        "budget_usd": _num(request_row.get("budget_usd")),
        "outcome_value_usd": _num(request_row.get("outcome_value_usd")),
        "incentive_cost_usd": _num(request_row.get("incentive_cost_usd")) or 0.0,
        "question": request_row.get("question") or "",
    }


def query_case_performance(case_id: str, campaign_id: str, as_of: str, request_row: dict,
                           unit_value_overrides: dict[str, float] | None = None) -> dict:
    """Collect cutoff-filtered evidence and computed metrics for one request.

    Returns a dict with ``scopes``, ``rows`` (one per campaign ad x case scope
    with visible delivery), ``peer_rows`` (peer benchmarks for the campaign),
    ``excluded_after_cutoff`` and ``visible_source_ids``.
    """
    idx = index()
    req = _req(request_row)
    as_of = as_of[:10]

    overrides = dict(unit_value_overrides or {})
    if req["objective"] == "net_value" and req["outcome_value_usd"] is None and not overrides:
        overrides = parse_unit_value_overrides(req["question"])

    visible: set[str] = {case_id, campaign_id}
    # Creatives of this campaign (client and linked peer ads) are always citable.
    visible.update(a["ad_id"] for a in idx.ads_by_campaign.get(campaign_id, []))
    excluded: dict[str, list[str]] = {"deliveries": [], "outcome_reports": [], "secondary_reports": [],
                                      "ad_limits": [], "ab_tests": [], "video_segments": []}

    scopes_out, rows = [], []
    for scope in sorted(idx.scopes_by_case.get(case_id, []), key=lambda s: id_num(s["scope_id"])):
        sid = scope["scope_id"]
        visible.add(sid)
        limits = active_ad_limits(sid, as_of)
        for lim in idx.limits_by_scope.get(sid, []):
            if is_on_or_before(lim["reported_on"], as_of):
                visible.add(lim["limit_id"])
            else:
                excluded["ad_limits"].append(lim["limit_id"])

        block = _scope_block_reasons(scope)
        sv = _scope_view(scope)
        sv["bookable"] = not block
        sv["block_reasons"] = block
        sv["ad_limits"] = {
            ad: {"active": s["active"], "upcoming": s["upcoming"],
                 "superseded_ids": [x["limit_id"] for x in s["superseded"]]}
            for ad, s in sorted(limits.items())
        }
        scopes_out.append(sv)

        by_ad: dict[str, list[dict]] = {}
        for d in idx.deliveries_by_scope.get(sid, []):
            if not is_on_or_before(d["delivery_date"], as_of):
                excluded["deliveries"].append(d["delivery_id"])
                continue
            visible.add(d["delivery_id"])
            by_ad.setdefault(d["ad_id"], []).append(d)

        for ad_id, dlist in sorted(by_ad.items(), key=lambda kv: id_num(kv[0])):
            ad = idx.ad_by_id.get(ad_id, {})
            dms = [_delivery_metrics(d, req, as_of) for d in sorted(dlist, key=lambda d: id_num(d["delivery_id"]))]
            for m in dms:
                visible.update(m["outcome_visible_ids"])
                visible.update(m["secondary_visible_ids"])
                excluded["outcome_reports"].extend(m["outcome_hidden_ids"])
                excluded["secondary_reports"].extend(m["secondary_hidden_ids"])
                for f in m["funnel"].values():
                    visible.add(f["report_id"])
                visible.update(s["segment_report_id"] for s in m["segments"])
                visible.update(a["comparison_id"] for a in m["ab"])

            lim_slot = limits.get(ad_id, {})
            active = lim_slot.get("active")
            unit_value, unit_value_source = req["outcome_value_usd"], "request.outcome_value_usd"
            if ad_id in overrides:
                unit_value, unit_value_source = overrides[ad_id], "question text / override"
            elif req["objective"] == "net_value" and unit_value is None and contribution_from_limit(active) is not None:
                unit_value, unit_value_source = contribution_from_limit(active), f"{active['limit_id']} reason"
            if unit_value is None:
                unit_value_source = None

            pooled = _pool(dms, req, as_of, unit_value, req["incentive_cost_usd"])

            caps = [float(scope["max_spend_usd"])] if scope.get("max_spend_usd") is not None else []
            if active is not None:
                caps.append(float(active["max_spend_usd"]))
            row_block = list(block)
            if ad.get("ad_source") != "campaign" or ad.get("campaign_id") != campaign_id:
                row_block.append("ad is not a campaign ad for this client")
            if active is not None and float(active["max_spend_usd"]) <= 0:
                row_block.append(f"ad limit {active['limit_id']} caps spend at $0")
            if pooled["secondary"]["meets_limit"] is False:
                row_block.append("secondary limit failed")
            elif pooled["secondary"]["meets_limit"] is None:
                row_block.append(f"secondary metric {pooled['secondary']['status']}")
            if pooled["primary"]["status"] in ("pending", "unavailable"):
                row_block.append(f"primary metric {pooled['primary']['status']}")

            reservation = _reservation_price(active)
            row = {
                "ad_variant_id": ad_id,
                "scope": {"scope_id": sid},
                **pooled,
                "region": scope.get("region"),
                "ad_source": ad.get("ad_source"),
                "media_path": ad.get("media_path") or None,
                "unit_value_usd": unit_value,
                "unit_value_source": unit_value_source,
                "incentive_cost_usd": req["incentive_cost_usd"],
                "scope_cap_usd": _num(scope.get("max_spend_usd")),
                "ad_limit": active,
                "upcoming_ad_limits": lim_slot.get("upcoming", []),
                "max_fundable_usd": min(caps) if caps else None,
                "fundable": not row_block,
                "block_reasons": row_block,
            }
            if reservation is not None and req["objective"] == "net_value":
                row["reservation_projection"] = project_reservation(row, reservation)
            rows.append(row)

    peer_rows = _peer_rows(campaign_id, req, as_of, visible)

    return {
        "case_id": case_id,
        "campaign_id": campaign_id,
        "as_of": as_of,
        "request": {k: v for k, v in req.items() if k != "question"},
        "unit_value_overrides": overrides,
        "scopes": scopes_out,
        "rows": rows,
        "peer_rows": peer_rows,
        "excluded_after_cutoff": {k: sorted(set(v), key=id_num) for k, v in excluded.items()},
        "visible_source_ids": sorted(visible),
    }


def _peer_rows(campaign_id: str, req: dict, as_of: str, visible: set[str]) -> list[dict]:
    """Benchmarks from peer ads linked to this client campaign."""
    idx = index()
    out = []
    for ad in idx.ads_by_campaign.get(campaign_id, []):
        if ad["ad_source"] != "peer":
            continue
        visible.add(ad["ad_id"])
        for d in sorted(idx.deliveries_by_ad.get(ad["ad_id"], []), key=lambda d: id_num(d["delivery_id"])):
            if not is_on_or_before(d["delivery_date"], as_of):
                continue
            visible.add(d["delivery_id"])
            m = _delivery_metrics(d, req, as_of)
            visible.update(m["outcome_visible_ids"])
            visible.update(m["secondary_visible_ids"])
            visible.update(f["report_id"] for f in m["funnel"].values())
            visible.update(s["segment_report_id"] for s in m["segments"])
            pooled = _pool([m], req, as_of, req["outcome_value_usd"], req["incentive_cost_usd"])
            scope = idx.scope_by_id.get(d["scope_id"], {})
            secs = {r["metric"]: r for r in idx.secondary_by_delivery.get(d["delivery_id"], [])
                    if is_on_or_before(r["reported_on"], as_of)}
            out.append({
                "ad_variant_id": ad["ad_id"],
                "brand": ad["brand"],
                "scope": _scope_view(scope) if scope else {"scope_id": d["scope_id"]},
                **pooled,
                "other_secondary_metrics": {k: {"numerator": v["numerator"], "denominator": v["denominator"],
                                                "report_id": v["report_id"]} for k, v in secs.items()
                                            if k != req["secondary_metric"]},
                "media_path": ad.get("media_path") or None,
                "note": "Peer benchmark only. Not bookable. Use only when goal, audience and window are comparable.",
            })
    return out


def to_decision_metric(row: dict, include_counts: bool = True) -> dict:
    """Project a performance row onto the ``decision_metrics_json`` item shape."""
    sec = {k: row["secondary"][k] for k in ("name", "value", "unit", "status", "operator", "limit", "meets_limit")}
    out: dict[str, Any] = {"ad_variant_id": row["ad_variant_id"], "scope": {"scope_id": row["scope"]["scope_id"]}}
    if include_counts:
        out["spend_usd"] = row["spend_usd"]
        if row["qualifying_outcomes"] is not None:
            out["qualifying_outcomes"] = row["qualifying_outcomes"]
    out["primary"] = dict(row["primary"])
    out["secondary"] = sec
    return out


def project_reservation(row: dict, reservation_usd: float, contribution_usd: float | None = None,
                        incentive_usd: float | None = None) -> dict:
    """Project whole outcomes and net value for a full reservation price.

    projected = floor(reservation * historical_outcomes / historical_spend);
    net = projected * (contribution - incentive) - reservation.
    """
    if row.get("qualifying_outcomes") is None or not row.get("spend_usd"):
        return {"projected_outcomes": None, "projected_net_value_usd": None, "status": "unavailable"}
    res = to_fraction(reservation_usd)
    projected = math.floor(res * row["qualifying_outcomes"] / to_fraction(row["spend_usd"]))
    contrib = contribution_usd if contribution_usd is not None else row.get("unit_value_usd")
    inc = incentive_usd if incentive_usd is not None else row.get("incentive_cost_usd") or 0.0
    out = {"projected_outcomes": projected, "status": "projected", "reservation_usd": float(res)}
    if row.get("spend_usd"):
        out["projected_cost_per_outcome_usd"] = round2(res / projected) if projected else None
    if contrib is not None:
        out["projected_net_value_usd"] = round2(projected * (to_fraction(contrib) - to_fraction(inc)) - res)
    else:
        out["projected_net_value_usd"] = None
    return out
