"""Gọi model trả JSON, có đo token (telemetry) và thử lại 1 lần khi JSON hỏng.

Model tên `gpt-*` đi OpenAI (Chat Completions), còn lại đi Gemini. Chọn gpt-6-luna
làm mặc định ngày 2026-11-11 sau so sánh 3 lần chạy trên 8 buổi (topi-phone-test/
model-comparison-2026-11-11.md): rẻ hơn ~6 lần, trích dẫn sát transcript hơn, kế
hoạch ổn định hơn Gemini 3.5 Flash-Lite thinking high.
"""
import asyncio
import contextvars
import json
import logging
import random
import re
import time
from types import SimpleNamespace
from typing import Any

import httpx
from google.genai import types

from ...core.config import get_settings
from ..telemetry.usage import track

logger = logging.getLogger(__name__)

_FENCE = re.compile(r"^```(?:json)?\s*|\s*```$", re.MULTILINE)
_OPENAI_URL = "https://api.openai.com/v1/chat/completions"
_OPENAI_TIMEOUT = httpx.Timeout(600.0, connect=10.0)


def _parse(text: str) -> Any:
    return json.loads(_FENCE.sub("", (text or "").strip()))


def is_openai(model: str) -> bool:
    return model.startswith("gpt-")


# A flex call usually answers in under a minute; one that hangs goes at the standard price after 5 minutes.
_FLEX_TIMEOUT = httpx.Timeout(300.0, connect=10.0)


# The tier the caller of /topi/run-v2 asked for (request field service_tier); None = the setting topi_v2_service_tier.
REQUEST_TIER: contextvars.ContextVar = contextvars.ContextVar("topi_request_tier", default=None)
# time.monotonic() after which no call of this request goes on flex any more (topi_flex_request_budget_seconds): a busy
# flex must not push the lesson past the caller's wait, which would have it re-run and paid for twice (review 2026-12-18).
FLEX_UNTIL: contextvars.ContextVar = contextvars.ContextVar("topi_flex_until", default=None)


def service_tier(feature: str, model: str) -> str | None:
    """Flex (half price, slower, sometimes full) only for the lesson analysis of /topi/run-v2 (features topi2_*),
    which runs in the background. Never for chat or Topi v1, which a person or the live app waits on.
    Measured 2026-12-18: price halved (developers.openai.com/api/docs/pricing); a trivial call took about 10 s instead of 1 s."""
    tier = REQUEST_TIER.get() or getattr(get_settings(), "topi_v2_service_tier", "") or ""
    if tier == "flex" and (until := FLEX_UNTIL.get()) is not None and time.monotonic() >= until:
        return None
    return tier if tier != "default" and feature.startswith("topi2_") and is_openai(model) else None


async def _post(body: dict, key: str, timeout: httpx.Timeout):
    async with httpx.AsyncClient(timeout=timeout) as http:
        return await http.post(_OPENAI_URL, json=body, headers={"Authorization": f"Bearer {key}"})


def _retry_after(r, attempt: int) -> float:
    """OpenAI's flex guide: retry-after-ms, then Retry-After, else exponential backoff with jitter. Never less than the
    backoff, so short hints cannot use up the wait in a few seconds."""
    backoff = min(60.0, 2.0 ** attempt) + random.uniform(0, 1)
    h = getattr(r, "headers", None) or {}
    try:
        if h.get("retry-after-ms"):
            return max(float(h["retry-after-ms"]) / 1000, backoff)
        if h.get("retry-after"):
            return max(float(h["retry-after"]), backoff)
    except ValueError:
        pass
    return backoff


async def _flex(body: dict, key: str):
    """One request on flex, retried while flex has no room (429, which is not billed) for up to
    topi_flex_max_wait_seconds, and never past the request's FLEX_UNTIL. None when flex stays full or the request
    times out: the caller then decides whether to pay the standard price (topi_flex_fallback)."""
    t0 = time.monotonic()
    stop = t0 + getattr(get_settings(), "topi_flex_max_wait_seconds", 300)
    if (until := FLEX_UNTIL.get()) is not None:
        stop = min(stop, until)
    attempt = 0
    while True:
        try:
            r = await _post(dict(body, service_tier="flex"), key, _FLEX_TIMEOUT)
        except httpx.TimeoutException:
            logger.warning("topi: flex quá giờ, không đợi nữa")
            return None
        if r.status_code != 429:
            return r
        wait = _retry_after(r, attempt)
        attempt += 1
        if time.monotonic() + wait > stop:
            return None
        await asyncio.sleep(wait)


async def _openai_call(*, model: str, system: str, prompt: str, max_output_tokens: int,
                       tier: str | None = None) -> tuple[str, Any]:
    """Một lời gọi Chat Completions. Trả (text, response giả dạng Gemini cho telemetry).

    Không gửi temperature: gpt-6-luna chỉ nhận mặc định. Không đặt reasoning_effort:
    mức mặc định (medium) tốt bằng high trong so sánh, rẻ và nhanh hơn ~2 lần (low: chất lượng giảm, đo 2026-12-18).
    tier "flex": nửa giá; khi flex hết chỗ quá lâu thì gọi giá thường nếu topi_flex_fallback, không thì báo lỗi.
    """
    s = get_settings()
    key = s.openai_api_key
    if not key:
        raise RuntimeError("OPENAI_API_KEY chưa đặt — Topi cần key khi model là gpt-*")
    body = {
        "model": model,
        # response_format json_object bắt buộc có chữ "JSON" trong messages.
        "messages": [{"role": "system", "content": system + "\nTrả về đúng một JSON object."},
                     {"role": "user", "content": prompt}],
        "response_format": {"type": "json_object"},
        "max_completion_tokens": max_output_tokens,
    }
    r = await _flex(body, key) if tier == "flex" else None
    if tier == "flex" and r is None:
        if not getattr(s, "topi_flex_fallback", True):
            raise RuntimeError("OpenAI flex hết chỗ quá lâu và topi_flex_fallback tắt")
        logger.warning("topi: flex hết chỗ, gọi giá thường")
    if r is None:
        r = await _post(body, key, _OPENAI_TIMEOUT)
    if r.status_code >= 400:
        raise RuntimeError(f"OpenAI HTTP {r.status_code}: {r.text[:300]}")
    data = r.json()
    usage = data.get("usage") or {}
    reasoning = (usage.get("completion_tokens_details") or {}).get("reasoning_tokens") or 0
    cached = (usage.get("prompt_tokens_details") or {}).get("cached_tokens") or 0
    meta = SimpleNamespace(
        prompt_token_count=usage.get("prompt_tokens", 0),
        candidates_token_count=(usage.get("completion_tokens", 0) or 0) - reasoning,
        thoughts_token_count=reasoning,
        cached_content_token_count=cached,
        total_token_count=usage.get("total_tokens", 0),
    )
    text = ((data.get("choices") or [{}])[0].get("message") or {}).get("content") or ""
    # the tier OpenAI actually served, so telemetry prices it right
    return text, SimpleNamespace(usage_metadata=meta, service_tier=data.get("service_tier"))


async def generate_json(client, *, model: str, feature: str, system: str, prompt: str,
                        temperature: float = 0.2, max_output_tokens: int = 32768) -> Any:
    last: Exception | None = None
    for attempt in range(2):
        t0 = time.monotonic()
        with track(feature, model) as t:
            if is_openai(model):
                text, resp = await _openai_call(model=model, system=system, prompt=prompt,
                                                max_output_tokens=max_output_tokens, tier=service_tier(feature, model))
                if getattr(resp, "service_tier", None) == "flex":
                    t.set_model(f"{model}:flex")  # priced at the flex rate
                t.done(resp)
            else:
                level = get_settings().topi_thinking_level
                cfg = types.GenerateContentConfig(
                    temperature=temperature,
                    system_instruction=system,
                    response_mime_type="application/json",
                    max_output_tokens=max_output_tokens,
                    # 3.5 Flash-Lite mặc định không suy nghĩ và bỏ sót bằng chứng; "high" cần cho Topi.
                    thinking_config=types.ThinkingConfig(thinking_level=level) if level else None,
                )
                text = t.done(await client.aio.models.generate_content(model=model, contents=prompt,
                                                                       config=cfg)).text or ""
        try:
            return _parse(text)
        except json.JSONDecodeError as e:
            last = e
            logger.warning("topi %s: JSON hỏng (lần %d, %.0fs)", feature, attempt + 1, time.monotonic() - t0)
    raise last  # type: ignore[misc]
