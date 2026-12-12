"""Unit tests for LLMClient using a fake OpenAI-style client (no network)."""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace

import httpx
import openai
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from agent.llm_client import LLMClient, LLMError, extract_json  # noqa: E402
from agent.schemas import CriticVerdict  # noqa: E402

GOOD = '{"approved": true, "issues": [], "summary": "ok"}'


def _resp(text: str):
    return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=text))],
                           usage=SimpleNamespace(prompt_tokens=10, completion_tokens=5))


class FakeOpenAI:
    def __init__(self, script):
        self.script = list(script)
        self.calls = []
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

    async def _create(self, **kwargs):
        self.calls.append(kwargs)
        item = self.script.pop(0)
        if isinstance(item, BaseException):
            raise item
        return _resp(item)


def _client(script):
    fake = FakeOpenAI(script)
    c = LLMClient(base_url="x", api_key="k", planner_model="p", critic_model="c",
                  backoff_base=0.001, client=fake)
    return c, fake


def test_extract_json_fenced():
    assert extract_json('text ```json\n{"a": 1}\n``` more') == {"a": 1}
    assert extract_json('prefix {"a": 2} suffix') == {"a": 2}


def test_complete_json_fenced_and_usage():
    c, fake = _client(["```json\n" + GOOD + "\n```"])
    v = asyncio.run(c.complete_json("critic", "s", "u", CriticVerdict, case_id="case_01"))
    assert v.approved
    assert fake.calls[0]["temperature"] == 0
    assert fake.calls[0]["response_format"] == {"type": "json_object"}
    rec = c.usage.records()[0]
    assert (rec["model"], rec["role"], rec["case_id"], rec["prompt_tokens"], rec["completion_tokens"]) == \
           ("c", "critic", "case_01", 10, 5)
    assert c.usage.summary()["total_tokens"] == 15


def test_retries_on_rate_limit_then_succeeds():
    req = httpx.Request("POST", "http://x")
    rl = openai.RateLimitError("slow", response=httpx.Response(429, request=req), body=None)
    c, fake = _client([rl, rl, GOOD])
    asyncio.run(c.complete_json("critic", "s", "u", CriticVerdict, case_id="c"))
    assert len(fake.calls) == 3
    assert c.usage.records()[0]["attempts"] == 3


def test_invalid_output_retries_once_then_fails():
    c, fake = _client(["not json", "still not json"])
    with pytest.raises(LLMError):
        asyncio.run(c.complete_json("critic", "s", "u", CriticVerdict, case_id="c"))
    assert len(fake.calls) == 2
    assert c.usage.records()[0]["ok"] is False
