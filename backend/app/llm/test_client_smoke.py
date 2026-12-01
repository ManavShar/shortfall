"""Smoke tests for app.llm.client.

Offline checks always run. Live checks run against whatever providers the
environment configures (LLM_BASE_URL/LLM_API_KEY/LLM_MODEL and/or HF_TOKEN) and
are skipped when none is set.

    cd backend
    python -m pytest app/llm/test_client_smoke.py -v      # with pytest
    python -m app.llm.test_client_smoke                    # without pytest
"""

from __future__ import annotations

import json
import os
import sys
import time
from typing import Literal

from pydantic import BaseModel, Field

from app.llm import client as llm
from app.llm.client import LLMClient, LLMError, Provider

try:
    import pytest
except ImportError:  # running as a plain script
    pytest = None


def _live_configured() -> bool:
    return bool(os.getenv("LLM_BASE_URL") and os.getenv("LLM_API_KEY")) or bool(os.getenv("HF_TOKEN"))


def _skip_if_offline() -> None:
    if not _live_configured():
        msg = "no LLM provider configured (LLM_BASE_URL/LLM_API_KEY or HF_TOKEN)"
        if pytest is not None:
            pytest.skip(msg)
        raise _Skip(msg)


class _Skip(Exception):
    pass


STOCK_TOOL = {
    "type": "function",
    "function": {
        "name": "check_stock",
        "description": "Return on-hand units of a drug at one hospital site.",
        "parameters": {
            "type": "object",
            "properties": {
                "drug": {"type": "string", "description": "Generic drug name"},
                "site": {"type": "string", "enum": ["north", "central", "south"]},
            },
            "required": ["drug", "site"],
        },
    },
}


class Substitution(BaseModel):
    drug: str
    alternatives: list[str] = Field(min_length=1, max_length=3)
    route: Literal["oral", "iv", "im", "topical"]
    confidence: float = Field(ge=0, le=1)


# ----------------------------------------------------------------------------- offline


def test_extract_json_variants():
    assert llm._extract_json('{"a": 1}') == {"a": 1}
    assert llm._extract_json('```json\n{"a": 2}\n```') == {"a": 2}
    assert llm._extract_json('Here you go: {"a": 3} hope it helps') == {"a": 3}


def test_text_tool_call_recovery():
    content = 'Checking.<tool_call>\n{"name": "check_stock", "arguments": {"drug": "amoxicillin", "site": "north"}}\n</tool_call>'
    rest, calls = llm._extract_text_tool_calls(content)
    assert rest == "Checking."
    assert len(calls) == 1 and calls[0].name == "check_stock"
    assert calls[0].arguments == {"drug": "amoxicillin", "site": "north"}


def test_no_provider_raises():
    c = LLMClient()
    c.primary = Provider("colab-vllm", None, None, "m", 5)
    c.fallback = Provider("hf-router", "https://example.invalid/v1", None, "m", 5)
    try:
        c.chat([{"role": "user", "content": "hi"}])
    except LLMError:
        return
    raise AssertionError("expected LLMError")


def test_set_primary_normalises_url():
    c = LLMClient()
    c.set_primary("https://abc.trycloudflare.com/", "k", "some/model")
    assert c.primary.base_url == "https://abc.trycloudflare.com/v1"
    assert c.primary.model == "some/model"
    assert c.health()["providers"][0]["base_url"] == "https://abc.trycloudflare.com/v1"


# ----------------------------------------------------------------------------- live


def test_live_health():
    _skip_if_offline()
    llm.reset_client()
    h = llm.health(probe=True)
    print("health:", json.dumps(h, indent=2))
    assert h["active_provider"] is not None
    assert any(v.get("ok") for v in h["probe"].values()), h["probe"]


def test_live_chat():
    _skip_if_offline()
    r = llm.chat(
        [
            {"role": "system", "content": "You are a concise hospital pharmacy assistant."},
            {"role": "user", "content": "In one sentence, what is a therapeutic substitution?"},
        ],
        max_tokens=80,
    )
    print(f"chat via {r.provider}/{r.model} in {r.latency_s:.2f}s, usage={r.usage}\n  {r.content}")
    assert r.content and len(r.content) > 10
    assert r.usage.get("completion_tokens", 0) > 0


def test_live_tool_call_round_trip():
    _skip_if_offline()
    messages = [
        {"role": "system", "content": "Use the tools to answer stock questions. Never guess numbers."},
        {"role": "user", "content": "How much amoxicillin do we have at the central site?"},
    ]
    r = llm.chat(messages, tools=[STOCK_TOOL], temperature=0.0)
    print(f"tool call via {r.provider} in {r.latency_s:.2f}s: {[(t.name, t.arguments) for t in r.tool_calls]}")
    assert r.tool_calls, f"no tool call; content={r.content!r}"
    call = r.tool_calls[0]
    assert call.name == "check_stock"
    assert call.arguments.get("site") == "central"
    assert "amoxicillin" in str(call.arguments.get("drug", "")).lower()

    messages.append(r.assistant_message())
    messages.append({
        "role": "tool",
        "tool_call_id": call.id,
        "content": json.dumps({"drug": "amoxicillin", "site": "central", "units": 340}),
    })
    r2 = llm.chat(messages, tools=[STOCK_TOOL], temperature=0.0, max_tokens=120)
    print(f"final answer via {r2.provider}: {r2.content}")
    assert r2.content and "340" in r2.content


def test_live_chat_json():
    _skip_if_offline()
    parsed, r = llm.chat_json(
        [{"role": "user", "content": "Amoxicillin oral capsules are in shortage. Suggest oral alternatives."}],
        Substitution,
    )
    print(f"chat_json via {r.provider} in {r.latency_s:.2f}s (degraded={r.degraded}): {parsed.model_dump()}")
    assert isinstance(parsed, Substitution)
    assert parsed.route == "oral"


def test_live_chat_json_repair():
    """Force a first reply that cannot validate and check the repair round fixes it."""
    _skip_if_offline()
    c = llm.get_client()
    real_chat = c.chat
    calls = {"n": 0}

    def flaky_chat(messages, **kw):
        calls["n"] += 1
        if calls["n"] == 1:
            r = real_chat(messages, **kw)
            r.content = '{"drug": "amoxicillin", "alternatives": [], "route": "by mouth", "confidence": 2}'
            return r
        return real_chat(messages, **kw)

    c.chat = flaky_chat
    try:
        parsed, _ = c.chat_json(
            [{"role": "user", "content": "Amoxicillin oral capsules are short. Suggest alternatives."}],
            Substitution,
        )
    finally:
        del c.chat
    assert calls["n"] == 2
    assert isinstance(parsed, Substitution)


def test_live_failover_from_dead_primary():
    """A dead tunnel must fail over to the next provider and then be skipped while cooling down."""
    _skip_if_offline()
    live = [p for p in llm.get_client().providers if p.configured][0]
    c = LLMClient()
    c.primary = Provider("colab-vllm", "https://shortfall-dead-tunnel.invalid/v1", "x", live.model, 5)
    c.fallback = Provider("live", live.base_url, live.api_key, live.model, 60)
    t0 = time.monotonic()
    r = c.chat([{"role": "user", "content": "Reply with the single word: ok"}], max_tokens=5)
    first = time.monotonic() - t0
    assert r.provider == "live"
    assert c.primary.cooling_down()
    t0 = time.monotonic()
    r = c.chat([{"role": "user", "content": "Reply with the single word: ok"}], max_tokens=5)
    print(f"failover: first call {first:.2f}s, second call {time.monotonic() - t0:.2f}s, health={c.health()['active_provider']}")
    assert r.provider == "live"
    assert c.health()["active_provider"] == "live"


# ----------------------------------------------------------------------------- script mode


def _main() -> int:
    tests = [(n, f) for n, f in sorted(globals().items()) if n.startswith("test_") and callable(f)]
    failed = 0
    for name, fn in tests:
        try:
            fn()
            print(f"PASS {name}")
        except _Skip as exc:
            print(f"SKIP {name}: {exc}")
        except Exception as exc:  # noqa: BLE001
            failed += 1
            print(f"FAIL {name}: {type(exc).__name__}: {exc}")
    print(f"{len(tests) - failed}/{len(tests)} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(_main())
