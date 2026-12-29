"""Model adapters for the stateless Graph Planner (stdlib HTTP, zero required dependencies)."""

from __future__ import annotations

import asyncio
import json
import os
import re
import time
from typing import Any
import urllib.error
import urllib.request

from .types import ModelResponse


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
        max_attempts: int = 3,
        extra_headers: dict[str, str] | None = None,
    ) -> None:
        self.model = model.removeprefix("openrouter/")
        self.api_key = api_key
        self.base_url = base_url.rstrip("/")
        self.max_tokens = max_tokens
        self.timeout_s = float(timeout_s)
        self.max_attempts = max(1, int(max_attempts))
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
                    body_preview = exc.read().decode("utf-8", "ignore")[:240]
                except Exception:
                    pass
                last_err = f"HTTPError {exc.code}: {body_preview or exc.reason}"
                if attempt + 1 < self.max_attempts:
                    time.sleep(1.5)
            except Exception as exc:
                total_elapsed += time.perf_counter() - t0
                last_err = f"{type(exc).__name__}: {exc}"
                if attempt + 1 < self.max_attempts:
                    time.sleep(1.5)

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
