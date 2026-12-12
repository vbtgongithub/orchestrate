"""Phase 2 tests: runner loop, traces, checkpoint resume and CSV writer (mocked LLM)."""
from __future__ import annotations

import asyncio
import csv
import json
import sys
from pathlib import Path

import pytest

CODE_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(CODE_DIR))

from agent.llm_client import UsageRecord, UsageTracker  # noqa: E402
from agent.runner import run_case  # noqa: E402
from agent.schemas import CSV_COLUMNS, CampaignPlan, CriticIssue, CriticVerdict  # noqa: E402
from main import load_checkpoint, read_requests, run_batch, write_output  # noqa: E402
from tools.db import DATASET_DIR  # noqa: E402
from tools.verifier import plan_from_csv_row  # noqa: E402

REQUESTS = read_requests(DATASET_DIR / "sample_marketing_requests.csv")
with open(DATASET_DIR / "sample_output.csv", encoding="utf-8", newline="") as _f:
    EXPECTED = {r["case_id"]: r for r in csv.DictReader(_f)}


def good_plan(case_id: str) -> CampaignPlan:
    return plan_from_csv_row(EXPECTED[case_id])


def bad_plan(case_id: str) -> CampaignPlan:
    """Budget does not reconcile -> verify_plan ERROR."""
    p = good_plan(case_id)
    p.unallocated_budget_usd += 7
    return p


class FakeLLM:
    """Scripted stand-in for LLMClient: per-role queues of plans / verdicts."""

    def __init__(self, planner=None, repair=None, critic=None, fail_cases=()):
        self.queues = {"planner": list(planner or []), "repair": list(repair or []),
                       "critic": list(critic or [])}
        self.calls: list[tuple[str, str, str]] = []
        self.usage = UsageTracker()
        self.fail_cases = set(fail_cases)

    async def complete_json(self, role, system, user, model_cls, case_id=""):
        self.calls.append((role, case_id, user))
        if case_id in self.fail_cases:
            raise RuntimeError("boom")
        q = self.queues[role]
        item = q.pop(0) if len(q) > 1 else q[0]
        item = item(case_id) if callable(item) else item
        self.usage.record(UsageRecord("m", role, case_id, 100, 50, 5))
        return item


APPROVE = CriticVerdict(approved=True, issues=[], summary="ok")
BLOCK = CriticVerdict(approved=False, summary="bad", issues=[
    CriticIssue(category="budget_math", severity="blocker", field="unallocated_budget_usd",
                description="does not reconcile", suggested_fix="fix it")])


def test_happy_path_writes_trace(tmp_path):
    cid = REQUESTS[0]["case_id"]
    llm = FakeLLM(planner=[good_plan], critic=[APPROVE])
    plan, trace = asyncio.run(run_case(REQUESTS[0], llm, traces_dir=tmp_path))
    assert trace["converged"] and [c[0] for c in llm.calls] == ["planner", "critic"]
    saved = json.loads((tmp_path / f"{cid}.json").read_text(encoding="utf-8"))
    for key in ("tool_calls", "visible_source_ids", "history", "final_plan", "usage",
                "final_verifier_passed", "final_critic_approved"):
        assert key in saved
    tools = {c["tool"] for c in saved["tool_calls"]}
    assert {"load_brief", "query_case_performance", "query_ab_tests", "inspect_creative"} <= tools
    assert saved["history"][0]["stage"] == "draft"
    assert len(saved["usage"]) == 2


def test_repair_loop_feeds_errors_back(tmp_path):
    cid = REQUESTS[0]["case_id"]
    llm = FakeLLM(planner=[bad_plan], repair=[good_plan], critic=[BLOCK, APPROVE])
    plan, trace = asyncio.run(run_case(REQUESTS[0], llm, traces_dir=tmp_path))
    assert [c[0] for c in llm.calls] == ["planner", "critic", "repair", "critic"]
    repair_prompt = llm.calls[2][2]
    assert "ERROR" in repair_prompt and "does not reconcile" in repair_prompt
    assert trace["history"][0]["verifier_passed"] is False
    assert trace["history"][1]["stage"] == "repair_1" and trace["history"][1]["verifier_passed"]
    assert trace["converged"]
    assert plan.unallocated_budget_usd == good_plan(cid).unallocated_budget_usd


def test_repairs_capped_at_two(tmp_path):
    llm = FakeLLM(planner=[bad_plan], repair=[bad_plan], critic=[BLOCK])
    plan, trace = asyncio.run(run_case(REQUESTS[0], llm, traces_dir=tmp_path))
    assert [c[0] for c in llm.calls].count("repair") == 2
    assert len(trace["history"]) == 3 and trace["converged"] is False


def test_checkpoint_resume_and_csv(tmp_path):
    reqs = REQUESTS[:3]
    ckpt, out = tmp_path / "ck.jsonl", tmp_path / "out.csv"
    # Run 1: case 2 fails, others succeed.
    llm1 = FakeLLM(planner=[good_plan], critic=[APPROVE], fail_cases={reqs[1]["case_id"]})
    rows, failures = asyncio.run(run_batch(reqs, llm1, ckpt, 2, traces_dir=tmp_path / "t", progress=False))
    assert set(failures) == {reqs[1]["case_id"]} and len(rows) == 2
    assert set(load_checkpoint(ckpt)) == {reqs[0]["case_id"], reqs[2]["case_id"]}
    # Run 2: resume, only the failed case runs.
    llm2 = FakeLLM(planner=[good_plan], critic=[APPROVE])
    rows, failures = asyncio.run(run_batch(reqs, llm2, ckpt, 2, traces_dir=tmp_path / "t", progress=False))
    assert not failures and {c[1] for c in llm2.calls} == {reqs[1]["case_id"]}
    assert llm2.usage.summary()["cases"] == 3  # resumed usage re-seeded
    # CSV: input order, UTF-8, LF, header.
    assert write_output(out, reqs, rows) == 3
    raw = out.read_bytes()
    assert b"\r" not in raw and raw.endswith(b"\n")
    raw.decode("utf-8")
    with open(out, encoding="utf-8", newline="") as f:
        parsed = list(csv.DictReader(f))
    assert tuple(parsed[0].keys()) == CSV_COLUMNS
    assert [r["case_id"] for r in parsed] == [r["case_id"] for r in reqs]
    json.loads(parsed[0]["allocations_json"])
    # --no-resume discards the checkpoint.
    llm3 = FakeLLM(planner=[good_plan], critic=[APPROVE])
    asyncio.run(run_batch(reqs, llm3, ckpt, 2, resume=False, traces_dir=tmp_path / "t", progress=False))
    assert {c[1] for c in llm3.calls} == {r["case_id"] for r in reqs}
