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
