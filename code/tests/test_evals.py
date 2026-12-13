"""Phase 3 tests for code/evaluation/run_evals.py."""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from types import SimpleNamespace

CODE_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = CODE_DIR.parent
if str(CODE_DIR) not in sys.path:
    sys.path.insert(0, str(CODE_DIR))
if str(CODE_DIR / "evaluation") not in sys.path:
    sys.path.insert(0, str(CODE_DIR / "evaluation"))

import run_evals  # noqa: E402


def test_sample_output_deterministic_eval_passes_all_37(tmp_path: Path) -> None:
    eval_md = tmp_path / "evaluation.md"
    usage_md = tmp_path / "usage_report.md"
    results, checks = asyncio.run(
        run_evals.evaluate_run(
            requests_path=REPO_ROOT / "dataset" / "sample_marketing_requests.csv",
            output_path=REPO_ROOT / "dataset" / "sample_output.csv",
            traces_dir=tmp_path / "no_traces",
            eval_out=eval_md,
            usage_out=usage_md,
            usage_json=tmp_path / "no_usage.json",
            deterministic_only=True,
            require_traces=False,
        )
    )
    assert len(results) == 37
    assert all(r.passed for r in results), [r for r in results if not r.passed]
    assert any("Header match: PASS" in c for c in checks)
    ev_text = eval_md.read_text(encoding="utf-8")
    assert "**37/37 (100.0%)**" in ev_text
    assert b"\r\n" not in eval_md.read_bytes()
    assert b"\r\n" not in usage_md.read_bytes()


def test_trace_checks_and_usage_aggregation(tmp_path: Path) -> None:
    traces_dir = tmp_path / "traces"
    traces_dir.mkdir()
    (traces_dir / "case_01.json").write_text(
        json.dumps({"tool_calls": [{"tool": "load_brief"}, {"tool": "query_case_performance"}]}),
        encoding="utf-8",
    )
    eval_md = tmp_path / "evaluation.md"
    usage_md = tmp_path / "usage_report.md"
    usage_json = tmp_path / "usage.json"
    usage_json.write_text(
        json.dumps([{"model": "test-planner", "prompt_tokens": 1000, "completion_tokens": 200}]),
        encoding="utf-8",
    )

    # case_01 has ab_tests, so missing comparison tool in trace must fail evidence pillar
    results, _ = asyncio.run(
        run_evals.evaluate_run(
            requests_path=REPO_ROOT / "dataset" / "sample_marketing_requests.csv",
            output_path=REPO_ROOT / "dataset" / "sample_output.csv",
            traces_dir=traces_dir,
            eval_out=eval_md,
            usage_out=usage_md,
            usage_json=usage_json,
            deterministic_only=True,
            require_traces=True,
            limit=2,
        )
    )
    assert len(results) == 2
    assert results[0].evidence_ok is False
    assert any("comparison" in n.lower() for n in results[0].evidence_notes)
    assert results[1].evidence_ok is False
    assert any("Missing required trace" in n for n in results[1].evidence_notes)
    u_text = usage_md.read_text(encoding="utf-8")
    assert "`test-planner`" in u_text
    assert "1,200" in u_text


def test_mocked_judge_verdict_round_trip(tmp_path: Path, monkeypatch) -> None:
    class _FakeCompletions:
        async def create(self, **kwargs):
            payload = {
                "case_id": "case_01",
                "evidence_grounded": True,
                "creative_citations_accurate": True,
                "comparisons_valid": True,
                "question_fully_answered": True,
                "overall_pass": True,
                "issues": [],
                "verdict_summary": "Grounded and complete.",
            }
            return SimpleNamespace(
                choices=[SimpleNamespace(message=SimpleNamespace(content=json.dumps(payload)))],
                usage=SimpleNamespace(prompt_tokens=500, completion_tokens=100),
            )

    fake_client = SimpleNamespace(chat=SimpleNamespace(completions=_FakeCompletions()))
    monkeypatch.setenv("LLM_BASE_URL", "http://localhost:9999/v1")
    monkeypatch.setenv("LLM_API_KEY", "test-key")
    monkeypatch.setenv("JUDGE_MODEL", "fake-judge")

    import openai

    monkeypatch.setattr(openai, "AsyncOpenAI", lambda **kwargs: fake_client)

    eval_md = tmp_path / "evaluation.md"
    usage_md = tmp_path / "usage_report.md"
    results, _ = asyncio.run(
        run_evals.evaluate_run(
            requests_path=REPO_ROOT / "dataset" / "sample_marketing_requests.csv",
            output_path=REPO_ROOT / "dataset" / "sample_output.csv",
            traces_dir=tmp_path / "no_traces",
            eval_out=eval_md,
            usage_out=usage_md,
            usage_json=tmp_path / "no_usage.json",
            deterministic_only=False,
            require_traces=False,
            limit=1,
        )
    )
    assert len(results) == 1
    assert results[0].passed is True
    assert results[0].reasoning_ok is True
    assert "`fake-judge`" in usage_md.read_text(encoding="utf-8")


class _APIError(Exception):
    def __init__(self, status_code: int, message: str) -> None:
        super().__init__(message)
        self.status_code = status_code


class _ScriptedCompletions:
    """Returns scripted steps per model: an exception is raised, anything else is returned."""

    def __init__(self, script: dict[str, list]) -> None:
        self.script = {k: list(v) for k, v in script.items()}
        self.calls: list[dict] = []

    async def create(self, **kwargs):
        self.calls.append(kwargs)
        step = self.script[kwargs["model"]].pop(0)
        if isinstance(step, Exception):
            raise step
        return step


def _judge_ok_response() -> SimpleNamespace:
    payload = {
        "case_id": "case_01",
        "evidence_grounded": True,
        "creative_citations_accurate": True,
        "comparisons_valid": True,
        "question_fully_answered": True,
        "overall_pass": True,
        "issues": [],
        "verdict_summary": "Grounded and complete.",
    }
    return SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content=json.dumps(payload)))],
        usage=SimpleNamespace(prompt_tokens=500, completion_tokens=100),
    )


def _run_judge(client, model: str):
    async def _go():
        sem = asyncio.Semaphore(1)
        plan = SimpleNamespace(model_dump=lambda: {})
        return await run_evals._judge_one(
            client, model, "judge prompt", {"case_id": "case_01"}, plan, {}, [], sem
        )

    return asyncio.run(_go())


def test_judge_chain_rotates_past_404_model() -> None:
    comp = _ScriptedCompletions(
        {"gone-model": [_APIError(404, "model not found")], "live-model": [_judge_ok_response()]}
    )
    client = SimpleNamespace(chat=SimpleNamespace(completions=comp))

    verdict, usage = _run_judge(client, "gone-model, live-model")

    assert verdict.overall_pass is True
    assert usage["model"] == "live-model"
    assert [c["model"] for c in comp.calls] == ["gone-model", "live-model"]


def test_judge_drops_response_format_when_upstream_rejects_it() -> None:
    comp = _ScriptedCompletions(
        {
            "m1": [
                _APIError(400, "Unsupported parameter: response_format"),
                _judge_ok_response(),
            ]
        }
    )
    client = SimpleNamespace(chat=SimpleNamespace(completions=comp))

    verdict, usage = _run_judge(client, "m1")

    assert verdict.overall_pass is True
    assert "response_format" in comp.calls[0]
    assert "response_format" not in comp.calls[1]
    assert usage["model"] == "m1"


def test_judge_waits_out_soonest_reset_cooldown(monkeypatch) -> None:
    sleeps: list[float] = []

    async def _fake_sleep(seconds, *a, **kw):
        sleeps.append(seconds)

    monkeypatch.setattr(asyncio, "sleep", _fake_sleep)
    comp = _ScriptedCompletions(
        {
            "only-model": [
                _APIError(429, "Rate limited. Soonest reset ~7s"),
                _judge_ok_response(),
            ]
        }
    )
    client = SimpleNamespace(chat=SimpleNamespace(completions=comp))

    verdict, _ = _run_judge(client, "only-model")

    assert verdict.overall_pass is True
    assert sleeps == [9.0]  # 7s reset + 2s margin, as in llm_client.py
