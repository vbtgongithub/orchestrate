"""Per-case pipeline: evidence -> Planner -> Verifier -> Critic -> repair (max 2)."""

from __future__ import annotations

import json
import sys
from functools import lru_cache
from pathlib import Path
from typing import Any

CODE_DIR = Path(__file__).resolve().parents[1]
if str(CODE_DIR) not in sys.path:
    sys.path.insert(0, str(CODE_DIR))

from agent.llm_client import LLMClient, LLMError  # noqa: E402
from agent.schemas import CampaignPlan, CriticVerdict  # noqa: E402
from tools.briefs import load_brief  # noqa: E402
from tools.comparisons import query_ab_tests  # noqa: E402
from tools.creative import inspect_creative  # noqa: E402
from tools.db import index  # noqa: E402
from tools.performance import query_case_performance  # noqa: E402
from tools.verifier import verify_plan  # noqa: E402

PROMPTS_DIR = CODE_DIR / "prompts"
TRACES_DIR = CODE_DIR / "traces"
MAX_REPAIRS = 2


@lru_cache(maxsize=None)
def _prompt(name: str) -> str:
    return (PROMPTS_DIR / name).read_text(encoding="utf-8")


def _dumps(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"), default=str)


def _compact_packet(packet: dict) -> dict:
    """Trim redundant creative metadata for LLM prompts while keeping full trace evidence."""
    out = dict(packet)
    creatives = packet.get("creatives")
    if isinstance(creatives, dict):
        compact_creatives: dict[str, Any] = {}
        for ad_id, c in creatives.items():
            if not isinstance(c, dict):
                compact_creatives[ad_id] = c
                continue
            cc = {
                k: v
                for k, v in c.items()
                if k not in (
                    "copy_sentences",
                    "media_paths",
                    "shared_media_ad_ids",
                    "segment_delivery_ids",
                    "media_exists",
                    "media_description_status",
                )
            }
            if not cc.get("video_segments"):
                if isinstance(cc.get("media_description"), dict):
                    md = dict(cc["media_description"])
                    md.pop("segments", None)
                    cc["media_description"] = md
                if isinstance(cc.get("media_descriptions"), list):
                    cc["media_descriptions"] = [
                        {k: v for k, v in d.items() if k != "segments"} if isinstance(d, dict) else d
                        for d in cc["media_descriptions"]
                    ]
            compact_creatives[ad_id] = cc
        out["creatives"] = compact_creatives
    return out


def _collect_source_ids(obj: Any, out: set[str] | None = None) -> list[str]:
    """Gather ids stored under ``source_id`` / ``comparison_id`` keys anywhere in ``obj``."""
    found = out if out is not None else set()
    if isinstance(obj, dict):
        for k, v in obj.items():
            if k in ("source_id", "comparison_id") and isinstance(v, str):
                found.add(v)
            else:
                _collect_source_ids(v, found)
    elif isinstance(obj, list):
        for v in obj:
            _collect_source_ids(v, found)
    return sorted(found)


def gather_evidence(request_row: dict) -> tuple[dict, dict, list[dict]]:
    """Run all deterministic tools. Returns (evidence_packet, case_context, tool_calls)."""
    case_id = request_row["case_id"]
    campaign_id = request_row["campaign_id"]
    as_of = str(request_row["as_of"])[:10]
    calls: list[dict] = []

    brief = load_brief(campaign_id)
    calls.append({"tool": "load_brief", "args": {"campaign_id": campaign_id}, "source_ids": [campaign_id]})

    perf = query_case_performance(case_id, campaign_id, as_of, request_row)
    calls.append({"tool": "query_case_performance",
                  "args": {"case_id": case_id, "campaign_id": campaign_id, "as_of": as_of},
                  "source_ids": list(perf.get("visible_source_ids", []))})

    ab = query_ab_tests(case_id, as_of, request_row)
    calls.append({"tool": "query_ab_tests", "args": {"case_id": case_id, "as_of": as_of},
                  "source_ids": _collect_source_ids(ab)})

    creatives: dict[str, dict] = {}
    for ad in index().ads_by_campaign.get(campaign_id, []):
        ad_id = ad["ad_id"]
        res = inspect_creative(ad_id, case_id=case_id, as_of=as_of)
        creatives[ad_id] = res
        calls.append({"tool": "inspect_creative", "args": {"ad_id": ad_id, "case_id": case_id, "as_of": as_of},
                      "source_ids": _collect_source_ids(res) or [ad_id]})

    case_context = dict(perf)
    case_context["ab_tests"] = ab
    packet = {
        "brief": brief,
        "scopes": perf.get("scopes", []),
        "rows": perf.get("rows", []),
        "peer_rows": perf.get("peer_rows", []),
        "ab_tests": ab,
        "creatives": creatives,
        "unit_value_overrides": perf.get("unit_value_overrides", {}),
        "excluded_after_cutoff": perf.get("excluded_after_cutoff", {}),
        "visible_source_ids": perf.get("visible_source_ids", []),
    }
    return packet, case_context, calls


def _request_view(request_row: dict) -> dict:
    return {k: ("" if v is None else v) for k, v in request_row.items()}


def _planner_user(request_row: dict, packet: dict) -> str:
    return ("## Request\n" + _dumps(_request_view(request_row)) +
            "\n\n## Evidence (deterministic, as_of-filtered)\n" + _dumps(_compact_packet(packet)) +
            "\n\nReturn the CampaignPlan JSON object only.")


def _repair_user(request_row: dict, packet: dict, plan: CampaignPlan, verifier_issues: list[str],
                 verdict: CriticVerdict | None) -> str:
    critic_issues = [i.model_dump() for i in verdict.issues] if verdict else []
    return (_planner_user(request_row, packet) +
            "\n\n## Your previous draft (needs repair)\n" + _dumps(plan.model_dump(mode="json")) +
            "\n\n## Deterministic verifier issues (fix every ERROR)\n" + _dumps(verifier_issues) +
            "\n\n## Critic issues (fix every blocker)\n" + _dumps(critic_issues) +
            "\n\nReturn the corrected full CampaignPlan JSON object only.")


def _critic_user(request_row: dict, packet: dict, plan: CampaignPlan, verifier_issues: list[str]) -> str:
    return ("## Request\n" + _dumps(_request_view(request_row)) +
            "\n\n## Evidence (deterministic, as_of-filtered)\n" + _dumps(_compact_packet(packet)) +
            "\n\n## Draft CampaignPlan\n" + _dumps(plan.model_dump(mode="json")) +
            "\n\n## verify_plan issues\n" + _dumps(verifier_issues) +
            "\n\nReturn the CriticVerdict JSON object only.")


def save_trace(trace: dict, traces_dir: Path | None = None) -> Path:
    d = Path(traces_dir) if traces_dir else TRACES_DIR
    d.mkdir(parents=True, exist_ok=True)
    path = d / f"{trace['case_id']}.json"
    path.write_text(json.dumps(trace, ensure_ascii=False, indent=2, default=str) + "\n",
                    encoding="utf-8", newline="\n")
    return path


async def run_case(request_row: dict, llm_client: LLMClient, traces_dir: Path | None = None,
                   max_repairs: int = MAX_REPAIRS) -> tuple[CampaignPlan, dict]:
    """Produce the final plan and a trace dict for one request row."""
    case_id = request_row["case_id"]
    packet, case_context, tool_calls = gather_evidence(request_row)
    trace: dict[str, Any] = {
        "case_id": case_id,
        "request": _request_view(request_row),
        "tool_calls": tool_calls,
        "visible_source_ids": packet["visible_source_ids"],
        "excluded_after_cutoff": packet["excluded_after_cutoff"],
        "history": [],
        "errors": [],
    }
    planner_sys, critic_sys = _prompt("planner.md"), _prompt("critic.md")

    try:
        plan = await llm_client.complete_json("planner", planner_sys, _planner_user(request_row, packet),
                                              CampaignPlan, case_id=case_id)
        stage = "draft"
        verdict: CriticVerdict | None = None
        passed = False
        for attempt in range(max_repairs + 1):
            passed, issues = verify_plan(plan, request_row, case_context)
            verdict = await llm_client.complete_json("critic", critic_sys,
                                                     _critic_user(request_row, packet, plan, issues),
                                                     CriticVerdict, case_id=case_id)
            trace["history"].append({
                "stage": stage, "attempt": attempt,
                "plan": plan.model_dump(mode="json"),
                "verifier_passed": passed, "verifier_issues": issues,
                "critic": verdict.model_dump(mode="json"),
            })
            if passed and verdict.approved:
                break
            if attempt == max_repairs:
                break
            try:
                plan = await llm_client.complete_json(
                    "repair", planner_sys, _repair_user(request_row, packet, plan, issues, verdict),
                    CampaignPlan, case_id=case_id)
            except LLMError as exc:
                trace["errors"].append(f"repair attempt {attempt + 1} failed: {exc}")
                break
            stage = f"repair_{attempt + 1}"
        trace["converged"] = bool(passed and verdict and verdict.approved)
    finally:
        trace["usage"] = llm_client.usage.records(case_id)
        if not trace.get("history"):
            trace["converged"] = False
            save_trace(trace, traces_dir)

    trace["final_plan"] = plan.model_dump(mode="json")
    trace["final_verifier_passed"] = passed
    trace["final_critic_approved"] = bool(verdict and verdict.approved)
    save_trace(trace, traces_dir)
    return plan, trace
