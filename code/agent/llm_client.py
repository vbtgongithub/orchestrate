"""Async OpenAI-compatible LLM client with JSON parsing, retries and usage tracking."""

from __future__ import annotations

import asyncio
import json
import os
import random
import re
import threading
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, TypeVar

from dotenv import load_dotenv
from pydantic import BaseModel, ValidationError

CODE_DIR = Path(__file__).resolve().parents[1]
load_dotenv(CODE_DIR / ".env")

T = TypeVar("T", bound=BaseModel)

ROLE_MODEL_ENV = {
    "planner": "PLANNER_MODEL",
    "repair": "PLANNER_MODEL",
    "critic": "CRITIC_MODEL",
    "judge": "JUDGE_MODEL",
}
ROLE_ENDPOINT_ENV = {
    "planner": ("PLANNER_BASE_URL", "PLANNER_API_KEY"),
    "repair": ("PLANNER_BASE_URL", "PLANNER_API_KEY"),
    "critic": ("CRITIC_BASE_URL", "CRITIC_API_KEY"),
    "judge": ("JUDGE_BASE_URL", "JUDGE_API_KEY"),
}
_FENCE_RE = re.compile(r"```(?:json)?\s*(.*?)```", re.DOTALL | re.IGNORECASE)


class LLMError(RuntimeError):
    """Raised when a call fails permanently or its output cannot be parsed."""


def extract_json(text: str) -> Any:
    """Parse a JSON object from raw model text, tolerating fences and surrounding prose."""
    text = (text or "").strip()
    candidates = [text]
    candidates += [m.strip() for m in _FENCE_RE.findall(text)]
    start, end = text.find("{"), text.rfind("}")
    if start != -1 and end > start:
        candidates.append(text[start:end + 1])
    for c in candidates:
        try:
            return json.loads(c)
        except json.JSONDecodeError:
            continue
    raise LLMError(f"no valid JSON found in model output: {text[:200]!r}")


@dataclass
class UsageRecord:
    model: str
    role: str
    case_id: str
    prompt_tokens: int
    completion_tokens: int
    latency_ms: int
    attempts: int = 1
    ok: bool = True


class UsageTracker:
    """Thread-safe accumulator of per-call token usage."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._records: list[UsageRecord] = []

    def record(self, rec: UsageRecord) -> None:
        with self._lock:
            self._records.append(rec)

    def records(self, case_id: str | None = None) -> list[dict]:
        with self._lock:
            return [asdict(r) for r in self._records if case_id is None or r.case_id == case_id]

    def summary(self) -> dict:
        with self._lock:
            recs = list(self._records)
        by_model: dict[str, dict] = {}
        by_role: dict[str, dict] = {}
        for r in recs:
            for bucket, key in ((by_model, r.model), (by_role, r.role)):
                b = bucket.setdefault(key, {"calls": 0, "prompt_tokens": 0, "completion_tokens": 0,
                                            "total_tokens": 0, "latency_ms_total": 0})
                b["calls"] += 1
                b["prompt_tokens"] += r.prompt_tokens
                b["completion_tokens"] += r.completion_tokens
                b["total_tokens"] += r.prompt_tokens + r.completion_tokens
                b["latency_ms_total"] += r.latency_ms
        for bucket in (by_model, by_role):
            for b in bucket.values():
                b["latency_ms_avg"] = round(b["latency_ms_total"] / b["calls"], 1) if b["calls"] else 0
        pt = sum(r.prompt_tokens for r in recs)
        ct = sum(r.completion_tokens for r in recs)
        return {
            "total_calls": len(recs),
            "prompt_tokens": pt,
            "completion_tokens": ct,
            "total_tokens": pt + ct,
            "by_model": by_model,
            "by_role": by_role,
            "cases": len({r.case_id for r in recs}),
        }

    def load_records(self, records: list[dict]) -> None:
        """Re-seed from previously saved records (used when resuming a run)."""
        with self._lock:
            self._records.extend(UsageRecord(**r) for r in records)


def _is_retryable(exc: BaseException) -> bool:
    import httpx
    import openai

    if isinstance(exc, (openai.RateLimitError, openai.APITimeoutError, openai.APIConnectionError,
                        httpx.TimeoutException, asyncio.TimeoutError)):
        return True
    if isinstance(exc, openai.APIStatusError):
        return exc.status_code in (408, 409, 413, 429) or exc.status_code >= 500
    return False


class LLMClient:
    """Async client: ``await client.complete_json(role, system, user, Model, case_id=...)``."""

    def __init__(self, base_url: str | None = None, api_key: str | None = None,
                 planner_model: str | None = None, critic_model: str | None = None,
                 max_retries: int = 10, backoff_base: float = 2.0, backoff_max: float = 60.0,
                 timeout: float | None = None, client: Any | None = None) -> None:
        self.base_url = base_url or os.getenv("LLM_BASE_URL")
        self.api_key = api_key or os.getenv("LLM_API_KEY") or "none"
        self.models = {
            "planner": planner_model or os.getenv("PLANNER_MODEL", ""),
            "critic": critic_model or os.getenv("CRITIC_MODEL", ""),
            "judge": os.getenv("JUDGE_MODEL", ""),
        }
        self.models["repair"] = self.models["planner"]
        self.max_retries = max_retries
        self.backoff_base = backoff_base
        self.backoff_max = backoff_max
        self.timeout = float(timeout if timeout is not None else os.getenv("REQUEST_TIMEOUT_SECONDS", "120"))
        self.max_concurrency = int(os.getenv("MAX_CONCURRENCY", "8"))
        self.usage = UsageTracker()
        self._client = client
        self._clients: dict[tuple[str | None, str], Any] = {}

    def _client_for(self, role: str) -> Any:
        if self._client is not None:
            return self._client
        url_env, key_env = ROLE_ENDPOINT_ENV.get(role, ("LLM_BASE_URL", "LLM_API_KEY"))
        base_url = os.getenv(url_env) or self.base_url
        api_key = os.getenv(key_env) or self.api_key
        cache_key = (base_url, api_key)
        if cache_key not in self._clients:
            from openai import AsyncOpenAI

            self._clients[cache_key] = AsyncOpenAI(
                base_url=base_url, api_key=api_key, timeout=self.timeout, max_retries=0
            )
        return self._clients[cache_key]

    @property
    def client(self) -> Any:
        return self._client_for("planner")

    def _model_for(self, role: str) -> str:
        model = self.models.get(role)
        if not model:
            raise LLMError(f"no model configured for role {role!r} ({ROLE_MODEL_ENV.get(role)})")
        return model.split(",")[0].strip()

    def _models_for(self, role: str) -> list[str]:
        raw = self.models.get(role)
        if not raw:
            raise LLMError(f"no model configured for role {role!r} ({ROLE_MODEL_ENV.get(role)})")
        models = [m.strip() for m in raw.split(",") if m.strip()]
        if not models:
            raise LLMError(f"no model configured for role {role!r} ({ROLE_MODEL_ENV.get(role)})")
        return models

    async def _chat(self, role: str, model: str, messages: list[dict], json_mode: bool) -> Any:
        kwargs: dict[str, Any] = {"model": model, "messages": messages, "temperature": 0}
        if json_mode:
            kwargs["response_format"] = {"type": "json_object"}
        return await asyncio.wait_for(
            self._client_for(role).chat.completions.create(**kwargs), timeout=self.timeout
        )

    async def complete_json(self, role: str, system: str, user: str, model_cls: type[T],
                            case_id: str = "") -> T:
        """Call the model, parse JSON and validate into ``model_cls``.

        Retries transient errors with exponential backoff. If the endpoint rejects
        ``response_format``, retries once without it. Parse/validation failures get
        one extra attempt that includes the error text.
        """
        models = self._models_for(role)
        model_idx = 0
        model = models[model_idx]
        messages = [{"role": "system", "content": system}, {"role": "user", "content": user}]
        json_mode = True
        parse_retries = 0
        attempts = 0
        prompt_tokens = completion_tokens = 0
        start = time.perf_counter()
        last_exc: BaseException | None = None
        while True:
            attempts += 1
            try:
                resp = await self._chat(role, model, messages, json_mode)
            except Exception as exc:  # noqa: BLE001
                last_exc = exc
                status = getattr(exc, "status_code", None)
                if json_mode and "response_format" in str(exc).lower():
                    json_mode = False
                    continue
                if (_is_retryable(exc) or status in (404, 410)) and model_idx + 1 < len(models):
                    model_idx += 1
                    model = models[model_idx]
                    json_mode = True
                    continue
                if _is_retryable(exc) and attempts <= self.max_retries:
                    model_idx = 0
                    model = models[model_idx]
                    delay = min(self.backoff_max, self.backoff_base ** (attempts - 1)) * (0.5 + random.random() / 2)
                    # Honor FreeLLM retryAtMs if it is a short cooldown (<= 65s)
                    m_retry = re.search(r"Soonest reset ~(\d+)s", str(exc))
                    if m_retry:
                        delay = max(delay, min(65.0, float(m_retry.group(1)) + 2.0))
                    await asyncio.sleep(delay)
                    continue
                self._record(model, role, case_id, prompt_tokens, completion_tokens, start, attempts, False)
                raise LLMError(f"{role} call failed after {attempts} attempts: {exc}") from exc

            usage = getattr(resp, "usage", None)
            prompt_tokens += int(getattr(usage, "prompt_tokens", 0) or 0)
            completion_tokens += int(getattr(usage, "completion_tokens", 0) or 0)
            content = resp.choices[0].message.content or ""
            try:
                data = extract_json(content)
                parsed = model_cls.model_validate(data)
            except (LLMError, ValidationError) as exc:
                last_exc = exc
                if parse_retries < 1:
                    parse_retries += 1
                    messages = messages + [
                        {"role": "assistant", "content": content},
                        {"role": "user", "content": f"Your reply was invalid: {str(exc)[:1500]}\n"
                                                    "Return ONLY the corrected JSON object."},
                    ]
                    continue
                self._record(model, role, case_id, prompt_tokens, completion_tokens, start, attempts, False)
                raise LLMError(f"{role} output invalid for {model_cls.__name__}: {exc}") from exc
            self._record(model, role, case_id, prompt_tokens, completion_tokens, start, attempts, True)
            return parsed

    def _record(self, model: str, role: str, case_id: str, pt: int, ct: int, start: float,
                attempts: int, ok: bool) -> None:
        self.usage.record(UsageRecord(model=model, role=role, case_id=case_id, prompt_tokens=pt,
                                      completion_tokens=ct,
                                      latency_ms=int((time.perf_counter() - start) * 1000),
                                      attempts=attempts, ok=ok))
