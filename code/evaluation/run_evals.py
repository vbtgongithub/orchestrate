"""End-to-end evaluator and LLM-as-a-Judge suite (Phase 3).

Evaluates an output CSV (and optional per-case traces) across three pillars:
1. Evidence Check (deterministic): tool trace & as_of cutoff compliance.
2. Decision Check (deterministic): CSV contract, schemas, and verify_plan().
3. Reasoning & Comparison Check (LLM-as-a-Judge): JudgeVerdict via judge.md.

Generates:
- code/evaluation/evaluation.md (one verdict per case_id)
- code/evaluation/usage_report.md (per-model calls, tokens, averages, costs)
"""

from __future__ import annotations

import argparse
import asyncio
import csv
import json
import os
import re
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from dotenv import load_dotenv

REPO_ROOT = Path(__file__).resolve().parents[2]
CODE_DIR = REPO_ROOT / "code"
if str(CODE_DIR) not in sys.path:
    sys.path.insert(0, str(CODE_DIR))

from agent.schemas import CSV_COLUMNS, CampaignPlan, JudgeVerdict  # noqa: E402
from tools.briefs import load_brief  # noqa: E402
from tools.comparisons import query_ab_tests  # noqa: E402
from tools.creative import inspect_creative  # noqa: E402
from tools.performance import query_case_performance  # noqa: E402
from tools.verifier import verify_plan  # noqa: E402

JUDGE_PROMPT_PATH = CODE_DIR / "prompts" / "judge.md"
_FENCE_RE = re.compile(r"^```(?:json)?\s*|\s*```$", re.M)

# Judge retry policy. Mirrors code/agent/llm_client.py: rotate to the next model on
# 404/410 and on transient errors, drop response_format when the upstream rejects it,
# and wait out "Soonest reset ~Ns" cooldowns once every model in the chain has failed.
_JUDGE_MAX_ATTEMPTS = 12
_JUDGE_BACKOFF_MAX = 60.0
_ROTATE_STATUS = frozenset({404, 410})
_FATAL_STATUS = frozenset({400, 401, 403, 422})
_COOLDOWN_RE = re.compile(r"Soonest reset ~(\d+)s")


def _judge_models(raw: str | None) -> list[str]:
    """Split a comma-separated JUDGE_MODEL value into an ordered fallback chain."""
    return [m.strip() for m in (raw or "").split(",") if m.strip()]


def _status_of(exc: BaseException) -> int | None:
    status = getattr(exc, "status_code", None)
    if status is None:
        status = getattr(getattr(exc, "response", None), "status_code", None)
    return status if isinstance(status, int) else None


@dataclass
class CaseEvalResult:
    case_id: str
    passed: bool
    evidence_ok: bool
    decision_ok: bool
    reasoning_ok: bool | None  # None when deterministic-only
    evidence_notes: list[str] = field(default_factory=list)
    decision_issues: list[str] = field(default_factory=list)
    reasoning_issues: list[str] = field(default_factory=list)
    steps_verified: list[str] = field(default_factory=list)
    summary: str = ""


def _read_csv_rows(path: Path) -> tuple[list[str], list[dict[str, str]], bool]:
    """Read CSV header, rows, and whether the file uses strict LF line endings."""
    raw = path.read_bytes()
    lf_only = b"\r\n" not in raw
    text = raw.decode("utf-8")
    reader = csv.DictReader(text.splitlines())
    return list(reader.fieldnames or []), list(reader), lf_only


def _build_case_context(req_row: dict[str, str]) -> dict[str, Any]:
    case_id = req_row["case_id"]
    campaign_id = req_row["campaign_id"]
    as_of = req_row["as_of"]
    ctx = query_case_performance(case_id, campaign_id, as_of, req_row)
    ctx["ab_tests"] = query_ab_tests(case_id, as_of, req_row)
    ctx["brief"] = load_brief(campaign_id)
    ad_ids = sorted({r["ad_variant_id"] for r in ctx.get("rows", [])} | {p["ad_variant_id"] for p in ctx.get("peer_rows", [])})
    ctx["creatives"] = {ad_id: inspect_creative(ad_id, case_id=case_id, as_of=as_of) for ad_id in ad_ids}
    return ctx


def _check_evidence_pillar(
    case_id: str,
    plan: CampaignPlan | None,
    case_context: dict[str, Any],
    trace_path: Path,
    require_traces: bool,
) -> tuple[bool, list[str], list[str]]:
    """Deterministic Evidence pillar: trace coverage + as_of source_id safety."""
    notes: list[str] = []
    steps: list[str] = []
    ok = True

    if trace_path.exists():
        try:
            trace = json.loads(trace_path.read_text(encoding="utf-8"))
        except Exception as exc:
            return False, [f"Malformed trace JSON ({exc})"], steps

        tool_calls = trace.get("tool_calls") or []
        called_names = {str(tc.get("tool") or tc.get("name") or "") for tc in tool_calls if isinstance(tc, dict)}
        if called_names:
            steps.extend(sorted(called_names))
        for required_hint in ("brief", "performance"):
            if not any(required_hint in name.lower() for name in called_names):
                ok = False
                notes.append(f"Trace missing '{required_hint}' tool call")
        if case_context.get("ab_tests") and not any("ab" in name.lower() or "comparison" in name.lower() for name in called_names):
            ok = False
            notes.append("Trace missing A/B comparison tool call despite visible ab_tests")
    elif require_traces:
        ok = False
        notes.append(f"Missing required trace file: {trace_path.name}")
    else:
        steps.append("no-trace (reference/csv mode)")

    if plan is not None:
        if not plan.evidence_refs_json:
            notes.append("WARN: evidence_refs_json is empty")
        hidden = {i for ids in case_context.get("excluded_after_cutoff", {}).values() for i in ids}
        leaked = [r.source_id for r in plan.evidence_refs_json if r.source_id in hidden]
        if leaked:
            ok = False
            notes.append(f"Post-cutoff source_ids cited in evidence_refs_json: {leaked}")
        steps.append(f"evidence_refs={len(plan.evidence_refs_json)}")

    return ok, notes, steps


def _extract_json(raw: str) -> dict[str, Any]:
    cleaned = _FENCE_RE.sub("", raw.strip()).strip()
    return json.loads(cleaned)


async def _judge_one(
    client: Any,
    model: str,
    judge_prompt: str,
    req_row: dict[str, str],
    plan: CampaignPlan,
    case_context: dict[str, Any],
    verifier_issues: list[str],
    sem: asyncio.Semaphore,
) -> tuple[JudgeVerdict, dict[str, Any]]:
    """Run LLM-as-a-Judge on one case, rotating through the comma-separated ``model`` chain."""
    models = _judge_models(model)
    if not models:
        raise RuntimeError("JUDGE_MODEL is empty; set one or more comma-separated model ids.")
    case_id = req_row["case_id"]
    compact_ctx = {
        "brief": {k: v for k, v in case_context.get("brief", {}).items() if k != "raw_markdown"},
        "scopes": case_context.get("scopes", []),
        "rows": case_context.get("rows", []),
        "peer_rows": case_context.get("peer_rows", []),
        "ab_tests": case_context.get("ab_tests", []),
        "creatives": case_context.get("creatives", {}),
        "excluded_after_cutoff": case_context.get("excluded_after_cutoff", {}),
    }
    user_payload = json.dumps(
        {
            "request": req_row,
            "plan": plan.model_dump(),
            "verifier_issues": verifier_issues,
            "evidence_context": compact_ctx,
        },
        ensure_ascii=False,
    )

    base_messages = [
        {"role": "system", "content": judge_prompt},
        {"role": "user", "content": user_payload},
    ]
    messages = list(base_messages)
    model_idx = 0
    json_mode = True
    attempts = 0
    parse_retries = 0
    cycles = 0
    cooldown = 0.0
    pass_statuses: set[int | None] = set()
    prompt_tokens = completion_tokens = 0
    last_err: BaseException | None = None

    async with sem:
        while attempts < _JUDGE_MAX_ATTEMPTS:
            current = models[model_idx]
            attempts += 1
            t0 = time.perf_counter()
            kwargs: dict[str, Any] = {"model": current, "temperature": 0, "messages": messages}
            if json_mode:
                kwargs["response_format"] = {"type": "json_object"}
            try:
                resp = await client.chat.completions.create(**kwargs)
            except Exception as exc:  # classified below; any failure either rotates, waits, or raises
                last_err = exc
                status = _status_of(exc)
                msg = str(exc)
                cooldown_match = _COOLDOWN_RE.search(msg)
                if cooldown_match:
                    cooldown = max(cooldown, min(65.0, float(cooldown_match.group(1)) + 2.0))
                if json_mode and "response_format" in msg.lower():
                    json_mode = False
                    continue
                if status in _FATAL_STATUS:
                    raise RuntimeError(f"Judge model {current} rejected {case_id} with HTTP {status}: {exc}") from exc
                pass_statuses.add(status)
                json_mode = True
                if model_idx + 1 < len(models):
                    model_idx += 1
                    continue
                if pass_statuses <= _ROTATE_STATUS:
                    raise RuntimeError(f"No judge model in the chain serves {case_id}: {models}") from exc
                # Every model failed this pass with a transient error: wait, then start over.
                cycles += 1
                await asyncio.sleep(max(min(_JUDGE_BACKOFF_MAX, 2**cycles), cooldown))
                cooldown = 0.0
                pass_statuses = set()
                model_idx = 0
                continue

            prompt_tokens += int(getattr(getattr(resp, "usage", None), "prompt_tokens", 0) or 0)
            completion_tokens += int(getattr(getattr(resp, "usage", None), "completion_tokens", 0) or 0)
            content = resp.choices[0].message.content or ""
            try:
                data = _extract_json(content)
                if not isinstance(data, dict):
                    raise ValueError("judge reply is not a JSON object")
                data.setdefault("case_id", case_id)
                verdict = JudgeVerdict.model_validate(data)
            except (ValueError, TypeError) as exc:
                last_err = exc
                if parse_retries < 1:
                    parse_retries += 1
                    messages = messages + [
                        {"role": "assistant", "content": content},
                        {
                            "role": "user",
                            "content": f"Your reply was invalid: {str(exc)[:1500]}\nReturn ONLY the corrected JSON object.",
                        },
                    ]
                    continue
                parse_retries = 0
                messages = list(base_messages)
                if model_idx + 1 < len(models):
                    model_idx += 1
                    continue
                raise RuntimeError(f"Judge output for {case_id} stayed invalid on every model: {exc}") from exc

            usage = {
                "model": current,
                "role": "judge",
                "case_id": case_id,
                "prompt_tokens": prompt_tokens,
                "completion_tokens": completion_tokens,
                "latency_ms": round((time.perf_counter() - t0) * 1000, 1),
                "attempts": attempts,
            }
            return verdict, usage

    raise RuntimeError(f"Judge failed for {case_id} after {attempts} attempts across {models}: {last_err}")


def _aggregate_usage(
    runtime_records: list[dict[str, Any]],
    judge_records: list[dict[str, Any]],
    num_requests: int,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Aggregate per-model call counts, tokens, averages, and estimated costs."""
    in_rate = float(os.getenv("MODEL_INPUT_COST_PER_1M", "0.0"))
    out_rate = float(os.getenv("MODEL_OUTPUT_COST_PER_1M", "0.0"))

    grouped: dict[tuple[str, str], dict[str, Any]] = {}
    for rec in [*runtime_records, *judge_records]:
        model = str(rec.get("model") or "unknown")
        provider = str(rec.get("provider") or os.getenv("LLM_PROVIDER", "OpenAI-Compatible / FreeLLMAPI"))
        key = (provider, model)
        bucket = grouped.setdefault(
            key,
            {"provider": provider, "model": model, "calls": 0, "input_tokens": 0, "output_tokens": 0},
        )
        bucket["calls"] += 1
        bucket["input_tokens"] += int(rec.get("prompt_tokens") or rec.get("input_tokens") or 0)
        bucket["output_tokens"] += int(rec.get("completion_tokens") or rec.get("output_tokens") or 0)

    rows = []
    tot_calls = tot_in = tot_out = 0
    tot_cost = 0.0
    denom = max(1, num_requests)
    for (_, _), b in sorted(grouped.items()):
        total_tok = b["input_tokens"] + b["output_tokens"]
        cost = (b["input_tokens"] / 1_000_000.0) * in_rate + (b["output_tokens"] / 1_000_000.0) * out_rate
        rows.append(
            {
                **b,
                "total_tokens": total_tok,
                "avg_tokens_per_request": round(total_tok / denom, 2),
                "estimated_cost_usd": round(cost, 6),
            }
        )
        tot_calls += b["calls"]
        tot_in += b["input_tokens"]
        tot_out += b["output_tokens"]
        tot_cost += cost

    tot_tokens = tot_in + tot_out
    totals = {
        "requests": num_requests,
        "calls": tot_calls,
        "input_tokens": tot_in,
        "output_tokens": tot_out,
        "total_tokens": tot_tokens,
        "avg_tokens_per_request": round(tot_tokens / denom, 2),
        "estimated_total_cost_usd": round(tot_cost, 6),
        "estimated_cost_per_request_usd": round(tot_cost / denom, 6),
    }
    return rows, totals


def render_evaluation_md(
    results: list[CaseEvalResult],
    file_checks: list[str],
    requests_path: Path,
    output_path: Path,
    deterministic_only: bool,
) -> str:
    passed = sum(1 for r in results if r.passed)
    failed = len(results) - passed
    rate = (passed / len(results) * 100.0) if results else 0.0
    mode = "Deterministic-Only" if deterministic_only else "Full (Deterministic + LLM-as-a-Judge)"

    lines = [
        "# Evaluation Report",
        "",
        f"- **Requests:** `{requests_path.as_posix()}` ({len(results)} cases)",
        f"- **Evaluated Output:** `{output_path.as_posix()}`",
        f"- **Mode:** {mode}",
        f"- **Overall Pass Rate:** **{passed}/{len(results)} ({rate:.1f}%)** ({failed} failed)",
        "",
        "## Output Contract File Checks",
        "",
    ]
    for chk in file_checks:
        lines.append(f"- {chk}")

    lines.extend(
        [
            "",
            "## Per-Case Verdicts",
            "",
            "| Case ID | Verdict | Evidence | Decision | Reasoning (Judge) | Steps / Notes |",
            "| :--- | :---: | :---: | :---: | :---: | :--- |",
        ]
    )
    for r in results:
        v = "PASS" if r.passed else "FAIL"
        ev = "PASS" if r.evidence_ok else "FAIL"
        dec = "PASS" if r.decision_ok else "FAIL"
        rea = "SKIP" if r.reasoning_ok is None else ("PASS" if r.reasoning_ok else "FAIL")
        detail_parts = []
        if r.steps_verified:
            detail_parts.append("steps: " + ", ".join(r.steps_verified))
        if r.evidence_notes:
            detail_parts.append("evidence: " + "; ".join(r.evidence_notes))
        if r.decision_issues:
            detail_parts.append("decision: " + "; ".join(r.decision_issues))
        if r.reasoning_issues:
            detail_parts.append("judge: " + "; ".join(r.reasoning_issues))
        if r.summary:
            detail_parts.append(r.summary)
        detail = " | ".join(detail_parts).replace("\n", " ").replace("|", "/")
        lines.append(f"| `{r.case_id}` | **{v}** | {ev} | {dec} | {rea} | {detail} |")

    return "\n".join(lines) + "\n"


def render_usage_md(rows: list[dict[str, Any]], totals: dict[str, Any], usage_json: Path) -> str:
    lines = [
        "# Token Usage & Cost Report",
        "",
        f"- **Scored Requests:** {totals['requests']}",
        f"- **Runtime Usage Source:** `{usage_json.as_posix()}` ({'found' if usage_json.exists() else 'not found; showing evaluator/available records'})",
        f"- **Total Model Calls:** {totals['calls']}",
        f"- **Total Tokens:** {totals['total_tokens']:,} (input: {totals['input_tokens']:,}, output: {totals['output_tokens']:,})",
        f"- **Average Tokens / Request:** {totals['avg_tokens_per_request']:,.2f}",
        f"- **Estimated Total Cost (USD):** `${totals['estimated_total_cost_usd']:.6f}`",
        f"- **Estimated Cost / Request (USD):** `${totals['estimated_cost_per_request_usd']:.6f}`",
        "",
        "## Per-Model Breakdown",
        "",
        "| Provider | Model | Calls | Input Tokens | Output Tokens | Total Tokens | Avg Tokens / Req | Est. Cost (USD) |",
        "| :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    if not rows:
        lines.append("| (none) | (deterministic-only / no LLM calls) | 0 | 0 | 0 | 0 | 0.00 | $0.000000 |")
    else:
        for r in rows:
            lines.append(
                f"| {r['provider']} | `{r['model']}` | {r['calls']} | {r['input_tokens']:,} | "
                f"{r['output_tokens']:,} | {r['total_tokens']:,} | {r['avg_tokens_per_request']:,.2f} | "
                f"${r['estimated_cost_usd']:.6f} |"
            )
    return "\n".join(lines) + "\n"


async def evaluate_run(
    requests_path: Path,
    output_path: Path,
    traces_dir: Path,
    eval_out: Path,
    usage_out: Path,
    usage_json: Path,
    deterministic_only: bool = False,
    require_traces: bool = False,
    concurrency: int = 8,
    limit: int | None = None,
) -> tuple[list[CaseEvalResult], list[str]]:
    load_dotenv(CODE_DIR / ".env")

    _, req_rows, _ = _read_csv_rows(requests_path)
    if limit is not None:
        req_rows = req_rows[:limit]

    file_checks: list[str] = []
    if not output_path.exists():
        raise FileNotFoundError(f"Output CSV not found: {output_path}")

    out_header, out_rows_list, lf_only = _read_csv_rows(output_path)
    file_checks.append(
        f"Header match: {'PASS' if out_header == list(CSV_COLUMNS) else f'FAIL (got {out_header})'}"
    )
    file_checks.append(f"Line endings LF-only: {'PASS' if lf_only else 'FAIL (CRLF detected)'}")

    out_by_id: dict[str, dict[str, str]] = {}
    dups: list[str] = []
    for row in out_rows_list:
        cid = row.get("case_id", "")
        if cid in out_by_id:
            dups.append(cid)
        out_by_id[cid] = row
    req_ids = [r["case_id"] for r in req_rows]
    missing_ids = [cid for cid in req_ids if cid not in out_by_id]
    file_checks.append(
        f"Case coverage: {len(req_ids) - len(missing_ids)}/{len(req_ids)} present"
        + (f" (missing: {missing_ids[:5]})" if missing_ids else "")
    )
    if dups:
        file_checks.append(f"Duplicate case_ids: FAIL ({dups[:5]})")

    use_judge = not deterministic_only
    judge_client = None
    judge_chain = _judge_models(
        os.getenv("JUDGE_MODEL") or os.getenv("CRITIC_MODEL") or os.getenv("PLANNER_MODEL")
    )
    judge_model = ",".join(judge_chain)
    judge_prompt = JUDGE_PROMPT_PATH.read_text(encoding="utf-8") if JUDGE_PROMPT_PATH.exists() else ""
    if use_judge:
        base_url = os.getenv("LLM_BASE_URL")
        api_key = os.getenv("LLM_API_KEY")
        if not base_url or not api_key or not judge_chain:
            raise RuntimeError(
                "LLM-as-a-Judge requires LLM_BASE_URL, LLM_API_KEY, and JUDGE_MODEL in code/.env "
                "(or pass --deterministic-only)."
            )
        from openai import AsyncOpenAI

        # max_retries=0: rotation and cooldown handling in _judge_one make the retry decisions.
        judge_client = AsyncOpenAI(
            base_url=base_url,
            api_key=api_key,
            timeout=float(os.getenv("REQUEST_TIMEOUT_SECONDS", "120")),
            max_retries=0,
        )
        print(f"Judge model chain: {' -> '.join(judge_chain)}", file=sys.stderr)

    sem = asyncio.Semaphore(max(1, concurrency))
    judge_tasks: list[tuple[int, asyncio.Task[tuple[JudgeVerdict, dict[str, Any]]]]] = []
    results: list[CaseEvalResult] = []

    for idx, req_row in enumerate(req_rows):
        cid = req_row["case_id"]
        out_row = out_by_id.get(cid)
        if out_row is None:
            results.append(
                CaseEvalResult(
                    case_id=cid,
                    passed=False,
                    evidence_ok=False,
                    decision_ok=False,
                    reasoning_ok=None if not use_judge else False,
                    decision_issues=["Missing row in output CSV"],
                )
            )
            continue

        ctx = _build_case_context(req_row)
        plan: CampaignPlan | None = None
        decision_issues: list[str] = []
        decision_ok = True
        try:
            plan = CampaignPlan.from_csv_row(out_row)
            ok_v, v_issues = verify_plan(plan, req_row, ctx)
            decision_issues = v_issues
            decision_ok = ok_v
        except Exception as exc:
            decision_ok = False
            decision_issues = [f"ERROR Schema parse failure: {exc}"]

        ev_ok, ev_notes, steps = _check_evidence_pillar(
            cid, plan, ctx, traces_dir / f"{cid}.json", require_traces=require_traces
        )
        res = CaseEvalResult(
            case_id=cid,
            passed=ev_ok and decision_ok,
            evidence_ok=ev_ok,
            decision_ok=decision_ok,
            reasoning_ok=None,
            evidence_notes=ev_notes,
            decision_issues=[i for i in decision_issues if i.startswith("ERROR")] or decision_issues[:3],
            steps_verified=steps,
        )
        results.append(res)

        if use_judge and plan is not None and judge_client is not None:
            task = asyncio.create_task(
                _judge_one(judge_client, judge_model, judge_prompt, req_row, plan, ctx, decision_issues, sem)
            )
            judge_tasks.append((idx, task))

    judge_records: list[dict[str, Any]] = []
    for idx, task in judge_tasks:
        verdict, usage = await task
        judge_records.append(usage)
        r = results[idx]
        r.reasoning_ok = verdict.overall_pass
        r.reasoning_issues = verdict.issues
        r.summary = verdict.verdict_summary
        r.passed = r.evidence_ok and r.decision_ok and verdict.overall_pass

    runtime_records: list[dict[str, Any]] = []
    if usage_json.exists():
        raw_u = json.loads(usage_json.read_text(encoding="utf-8"))
        if isinstance(raw_u, list):
            runtime_records = raw_u
        elif isinstance(raw_u, dict) and isinstance(raw_u.get("calls"), list):
            runtime_records = raw_u["calls"]

    usage_rows, usage_totals = _aggregate_usage(runtime_records, judge_records, len(req_rows))

    eval_out.parent.mkdir(parents=True, exist_ok=True)
    eval_out.write_bytes(
        render_evaluation_md(results, file_checks, requests_path, output_path, deterministic_only).encode("utf-8")
    )
    usage_out.parent.mkdir(parents=True, exist_ok=True)
    usage_out.write_bytes(render_usage_md(usage_rows, usage_totals, usage_json).encode("utf-8"))

    return results, file_checks


def main() -> None:
    parser = argparse.ArgumentParser(description="Evaluate campaign budget outputs and emit evaluation/usage reports.")
    parser.add_argument("--requests", type=Path, default=REPO_ROOT / "dataset" / "marketing_requests.csv")
    parser.add_argument("--output", type=Path, default=REPO_ROOT / "output.csv")
    parser.add_argument("--traces-dir", type=Path, default=CODE_DIR / "traces")
    parser.add_argument("--eval-out", type=Path, default=CODE_DIR / "evaluation" / "evaluation.md")
    parser.add_argument("--usage-out", type=Path, default=CODE_DIR / "evaluation" / "usage_report.md")
    parser.add_argument("--usage-json", type=Path, default=CODE_DIR / "cache" / "usage_stats.json")
    parser.add_argument("--deterministic-only", action="store_true", help="Skip LLM-as-a-Judge calls.")
    parser.add_argument("--require-traces", action="store_true", help="Fail if code/traces/<case_id>.json is missing.")
    parser.add_argument("--concurrency", type=int, default=8)
    parser.add_argument("--limit", type=int, default=None)
    args = parser.parse_args()

    results, _ = asyncio.run(
        evaluate_run(
            requests_path=args.requests,
            output_path=args.output,
            traces_dir=args.traces_dir,
            eval_out=args.eval_out,
            usage_out=args.usage_out,
            usage_json=args.usage_json,
            deterministic_only=args.deterministic_only,
            require_traces=args.require_traces,
            concurrency=args.concurrency,
            limit=args.limit,
        )
    )
    passed = sum(1 for r in results if r.passed)
    print(f"Evaluated {len(results)} cases: {passed}/{len(results)} passed. Reports written to {args.eval_out} and {args.usage_out}.")


if __name__ == "__main__":
    main()
