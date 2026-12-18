"""/topi/run-v2: the caller chooses how many analyses and whether they go on flex; without them, the server settings."""
import asyncio
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from app.models.topi import TopiRunV2Request
from app.routers import topi as route
from app.services.topi import llm


def _body(**kw):
    return TopiRunV2Request(lesson_id="L1", grade=8, transcript={"segments": [{"start": 0, "speaker": "tutor", "text": "x"}]}, **kw)


def _patch(monkeypatch, runs=3, tier="default"):
    seen = {}

    async def run_voted(client, segs, grade, *, model, n):
        seen.update(n=n, tier=llm.REQUEST_TIER.get(), v2_tier=llm.service_tier("topi2_lean_chain", model),
                    chat_tier=llm.service_tier("topi_chat_verify", model))
        return {"plan": {}}
    monkeypatch.setattr(route.v2_lean, "run_voted", run_voted)
    s = SimpleNamespace(topi_v2_model="gpt-6-luna", topi_v2_runs=runs, topi_v2_service_tier=tier,
                        topi_flex_request_budget_seconds=1200)
    monkeypatch.setattr(route, "get_settings", lambda: s)
    monkeypatch.setattr(llm, "get_settings", lambda: s)
    return seen


def _after(coro):
    """Run the route and read the request's variables in the SAME task afterwards (asyncio.run copies the context)."""
    async def go():
        try:
            await coro
        except Exception:  # noqa: BLE001
            pass
        return llm.REQUEST_TIER.get(), llm.FLEX_UNTIL.get()
    return asyncio.run(go())


def test_the_new_backend_asks_for_one_run_on_flex(monkeypatch):
    seen = _patch(monkeypatch)
    assert _after(route.run_v2(_body(runs=1, service_tier="flex"), gemini=None)) == (None, None)  # reset for the next request
    assert seen == {"n": 1, "tier": "flex", "v2_tier": "flex", "chat_tier": None}


def test_a_caller_that_says_nothing_gets_the_server_settings(monkeypatch):
    seen = _patch(monkeypatch, runs=3, tier="default")
    asyncio.run(route.run_v2(_body(), gemini=None))
    assert seen["n"] == 3 and seen["tier"] is None and seen["v2_tier"] is None


def test_the_tier_is_reset_when_topi_fails(monkeypatch):
    async def boom(*a, **k):
        raise RuntimeError("x")
    _patch(monkeypatch)
    monkeypatch.setattr(route.v2_lean, "run_voted", boom)
    assert _after(route.run_v2(_body(service_tier="flex"), gemini=None)) == (None, None)


def test_runs_and_tier_are_checked():
    with pytest.raises(ValidationError):
        _body(runs=0)
    with pytest.raises(ValidationError):
        _body(service_tier="fast")
