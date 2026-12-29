"""Model adapters for the stateless Graph Planner (stdlib HTTP, zero required dependencies)."""

from __future__ import annotations

import asyncio
import json
import os
import random
import re
import time
from typing import Any, Callable
import urllib.error
import urllib.request

from .types import ModelResponse

RETRYABLE_HTTP_STATUSES = frozenset({408, 409, 429, 500, 502, 503, 504})
TRANSIENT_402_RE = re.compile(
    r"in[-_ ]?flight|retry after|concurrent|rate|budget_exhausted|settle",
    re.I,
)


def _parse_retry_after(headers: Any) -> float | None:
    if headers is None:
        return None
    try:
        raw = headers.get("Retry-After") or headers.get("retry-after")
    except Exception:
        return None
    if not raw:
        return None
    try:
        val = float(str(raw).strip())
        return val if val > 0 else None
    except ValueError:
        return None


def _compute_backoff_s(
    retry_index: int,
    *,
    base_backoff_s: float,
    max_backoff_s: float,
    status_code: int | None = None,
    retry_after_s: float | None = None,
    jitter: bool = True,
) -> float:
    """Compute exponential backoff delay (seconds) with optional +/-15% jitter."""
    floor_base = max(0.0, float(base_backoff_s))
    if status_code in (402, 429) and floor_base > 0:
        floor_base = max(floor_base, min(10.0, float(max_backoff_s)))
    delay = min(float(max_backoff_s), floor_base * (2 ** max(0, int(retry_index))))
    if retry_after_s is not None and retry_after_s > 0:
        delay = min(float(max_backoff_s), max(delay, float(retry_after_s)))
    if jitter and delay > 0:
        delay *= random.uniform(0.85, 1.15)
        delay = min(float(max_backoff_s), delay)
    return round(delay, 3)


def extract_json_object(text: str) -> dict[str, Any]:
    s = text.strip()
    m = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", s, re.S)
    if m:
        s = m.group(1)
    start = s.find("{")
    end = s.rfind("}")
    if start != -1 and end != -1 and end > start:
        s = s[start : end + 1]
    obj = json.loads(s)
    if not isinstance(obj, dict):
        raise ValueError(f"Expected JSON object, got {type(obj).__name__}")
    return obj


class OpenAICompatibleModel:
    """Fault-tolerant OpenAI-compatible chat-completions JSON adapter (OpenRouter, OpenAI, Vertex proxy, Ollama)."""

    def __init__(
        self,
        model: str,
        *,
        api_key: str | None = None,
        base_url: str = "https://openrouter.ai/api/v1",
        max_tokens: int | None = None,
        timeout_s: float = 240.0,
        max_attempts: int = 5,
        base_backoff_s: float = 2.0,
        max_backoff_s: float = 120.0,
        jitter: bool = True,
        sleep_fn: Callable[[float], None] | None = None,
        extra_headers: dict[str, str] | None = None,
    ) -> None:
        self.model = model.removeprefix("openrouter/")
        self.api_key = api_key
        self.base_url = base_url.rstrip("/")
        self.max_tokens = max_tokens
        self.timeout_s = float(timeout_s)
        self.max_attempts = max(1, int(max_attempts))
        self.base_backoff_s = max(0.0, float(base_backoff_s))
        self.max_backoff_s = max(self.base_backoff_s, float(max_backoff_s))
        self.jitter = bool(jitter)
        self._sleep = sleep_fn or time.sleep
        self.extra_headers = dict(extra_headers or {})

    def _resolve_api_key(self) -> str:
        if self.api_key:
            return self.api_key
        for env_name in ("OPENROUTER_API_KEY", "OPENAI_API_KEY", "MODEL_PROXY_KEY", "SAINA_API_KEY"):
            val = os.getenv(env_name, "").strip()
            if val:
                return val
        raise RuntimeError("No API key provided and none found in OPENROUTER_API_KEY / OPENAI_API_KEY / MODEL_PROXY_KEY")

    def _complete_sync(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        reasoning_effort: str = "low",
    ) -> ModelResponse:
        key = self._resolve_api_key()
        url = f"{self.base_url}/chat/completions"
        base_eff = (reasoning_effort or "low").strip().lower()

        total_cost = 0.0
        total_in = 0
        total_out = 0
        total_elapsed = 0.0
        last_err = ""
        fallback_effort_used: str | None = None
        cur_max_tokens = self.max_tokens
        non_transient_402_retried = False

        for attempt in range(self.max_attempts):
            eff = base_eff
            prompt_text = user_prompt
            if attempt >= 1:
                prompt_text = (
                    user_prompt
                    + f"\n\nRETRY NOTE (attempt {attempt + 1}/{self.max_attempts}): Previous response failed ({last_err}). "
                    "Emit a complete, valid, concise JSON Graph Patch matching the schema now."
                )
                if "length" in last_err.lower() or "empty content" in last_err.lower():
                    eff = "low" if base_eff not in ("low", "off", "none", "disabled") else "off"
                    fallback_effort_used = eff
                if "402" in last_err and (cur_max_tokens is None or cur_max_tokens > 16384):
                    cur_max_tokens = 16384

            payload: dict[str, Any] = {
                "model": self.model,
                "messages": [
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": prompt_text},
                ],
                "temperature": 0.0,
                "response_format": {"type": "json_object"},
            }
            if cur_max_tokens is not None:
                payload["max_tokens"] = int(cur_max_tokens)
            if eff in ("off", "none", "disabled"):
                payload["reasoning"] = {"enabled": False}
            else:
                payload["reasoning_effort"] = eff

            headers = {
                "Authorization": f"Bearer {key}",
                "Content-Type": "application/json",
                "X-Title": "saina-harness",
                **self.extra_headers,
            }
            req = urllib.request.Request(url, data=json.dumps(payload).encode("utf-8"), headers=headers, method="POST")

            t0 = time.perf_counter()
            try:
                with urllib.request.urlopen(req, timeout=self.timeout_s) as resp:
                    data = json.loads(resp.read().decode("utf-8"))
                total_elapsed += time.perf_counter() - t0
                choice = (data.get("choices") or [{}])[0]
                msg = choice.get("message") or {}
                raw_text = (msg.get("content") or "").strip()
                finish_reason = choice.get("finish_reason")
                usage = data.get("usage") or {}
                total_cost += float(usage.get("cost") or 0.0)
                total_in += int(usage.get("prompt_tokens") or 0)
                total_out += int(usage.get("completion_tokens") or 0)
                if not raw_text:
                    raise ValueError(
                        f"Empty content (finish_reason={finish_reason}, reasoning_chars={len(str(msg.get('reasoning') or ''))})"
                    )
                patch = extract_json_object(raw_text)
                return ModelResponse(
                    ok=True,
                    patch=patch,
                    error=None,
                    fallback_effort_used=fallback_effort_used,
                    cost_usd=round(total_cost, 6),
                    input_tokens=total_in,
                    output_tokens=total_out,
                    elapsed_s=round(total_elapsed, 3),
                )
            except urllib.error.HTTPError as exc:
                total_elapsed += time.perf_counter() - t0
                body_preview = ""
                try:
                    body_preview = exc.read().decode("utf-8", "ignore")[:300]
                except Exception:
                    pass
                last_err = f"HTTPError {exc.code}: {body_preview or exc.reason}"
                is_transient_402 = exc.code == 402 and bool(TRANSIENT_402_RE.search(body_preview or ""))
                allow_one_402_cap_retry = (
                    exc.code == 402
                    and not is_transient_402
                    and not non_transient_402_retried
                    and (cur_max_tokens is None or cur_max_tokens > 16384)
                )
                if allow_one_402_cap_retry:
                    non_transient_402_retried = True
                retryable = (
                    exc.code in RETRYABLE_HTTP_STATUSES
                    or exc.code >= 500
                    or is_transient_402
                    or allow_one_402_cap_retry
                )
                if not retryable or attempt + 1 >= self.max_attempts:
                    break
                retry_after_s = _parse_retry_after(getattr(exc, "headers", None))
                delay = _compute_backoff_s(
                    attempt,
                    base_backoff_s=self.base_backoff_s,
                    max_backoff_s=self.max_backoff_s,
                    status_code=exc.code,
                    retry_after_s=retry_after_s,
                    jitter=self.jitter,
                )
                if delay > 0:
                    self._sleep(delay)
            except Exception as exc:
                total_elapsed += time.perf_counter() - t0
                last_err = f"{type(exc).__name__}: {exc}"
                if attempt + 1 < self.max_attempts:
                    delay = _compute_backoff_s(
                        attempt,
                        base_backoff_s=self.base_backoff_s,
                        max_backoff_s=self.max_backoff_s,
                        jitter=self.jitter,
                    )
                    if delay > 0:
                        self._sleep(delay)

        return ModelResponse(
            ok=False,
            patch=None,
            error=last_err,
            fallback_effort_used=fallback_effort_used,
            cost_usd=round(total_cost, 6),
            input_tokens=total_in,
            output_tokens=total_out,
            elapsed_s=round(total_elapsed, 3),
        )

    async def complete_json(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        reasoning_effort: str = "low",
    ) -> ModelResponse:
        return await asyncio.to_thread(
            self._complete_sync,
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            reasoning_effort=reasoning_effort,
        )
