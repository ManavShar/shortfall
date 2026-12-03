"""OpenAI-compatible LLM client with ordered provider failover.

Providers, tried in this order:

1. ``primary``: any OpenAI-compatible endpoint (Groq by default, or a self-hosted
   vLLM / Ollama server). Configured from ``LLM_BASE_URL`` / ``LLM_API_KEY`` /
   ``LLM_MODEL`` or at runtime with :func:`set_primary`. ``LLM_MODEL`` may list
   several comma-separated models; calls rotate across them when one is rate limited.
2. ``hf``: the Hugging Face Inference Providers router
   (``https://router.huggingface.co/v1``) using ``HF_TOKEN`` and ``HF_MODEL``.

Both speak the OpenAI chat-completions protocol, so one ``openai.OpenAI`` client
per provider is enough. A provider that fails is put on a short cooldown so a
dead endpoint does not add a timeout to every request.

Environment variables
---------------------
LLM_BASE_URL       primary base URL, e.g. https://api.groq.com/openai/v1
LLM_API_KEY        primary API key
LLM_MODEL          primary model id(s), comma-separated
LLM_TIMEOUT        primary request timeout in seconds (default 60; the app sets 180)
HF_TOKEN           Hugging Face token with Inference Providers permission
HF_MODEL           fallback model id (default Qwen/Qwen2.5-72B-Instruct)
HF_BASE_URL        fallback base URL (default https://router.huggingface.co/v1)
HF_TIMEOUT         fallback request timeout in seconds (default 90)
LLM_COOLDOWN_S     seconds a failed provider is skipped for (default 60)
"""

from __future__ import annotations

import json
import logging
import os
import re
import threading
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, TypeVar

import openai
from openai import (
    APIConnectionError,
    APIStatusError,
    APITimeoutError,
    BadRequestError,
    OpenAI,
    RateLimitError,
)
from pydantic import BaseModel, ValidationError

log = logging.getLogger("shortfall.llm")

DEFAULT_PRIMARY_MODEL = "openai/gpt-oss-120b,qwen/qwen3.8-27b,openai/gpt-oss-20b"
DEFAULT_HF_MODEL = "Qwen/Qwen2.5-72B-Instruct"
DEFAULT_HF_BASE_URL = "https://router.huggingface.co/v1"

T = TypeVar("T", bound=BaseModel)


class LLMError(RuntimeError):
    """Raised when no provider could answer the request."""

    def __init__(self, message: str, attempts: list[dict[str, Any]] | None = None):
        super().__init__(message)
        self.attempts = attempts or []


class LLMOutputError(LLMError):
    """Raised when structured output still fails validation after the repair retry."""


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: dict[str, Any]
    raw_arguments: str

    def to_openai(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "type": "function",
            "function": {"name": self.name, "arguments": self.raw_arguments},
        }


@dataclass
class ChatResult:
    content: str | None
    tool_calls: list[ToolCall]
    provider: str
    model: str
    latency_s: float
    usage: dict[str, int]
    finish_reason: str | None = None
    degraded: bool = False  # True when a schema was enforced by prompt instead of the server
    attempts: list[dict[str, Any]] = field(default_factory=list)

    def assistant_message(self) -> dict[str, Any]:
        """The assistant turn to append to ``messages`` before sending tool results back."""
        msg: dict[str, Any] = {"role": "assistant", "content": self.content or ""}
        if self.tool_calls:
            msg["tool_calls"] = [tc.to_openai() for tc in self.tool_calls]
        return msg

    def as_dict(self) -> dict[str, Any]:
        return {
            "content": self.content,
            "tool_calls": [
                {"id": t.id, "name": t.name, "arguments": t.arguments} for t in self.tool_calls
            ],
            "provider": self.provider,
            "model": self.model,
            "latency_s": round(self.latency_s, 3),
            "usage": self.usage,
            "finish_reason": self.finish_reason,
            "degraded": self.degraded,
        }


@dataclass
class Provider:
    name: str
    base_url: str | None
    api_key: str | None
    model: str
    timeout_s: float
    max_retries: int = 0
    failed_until: float = 0.0
    last_error: str | None = None
    _client: OpenAI | None = field(default=None, repr=False)

    @property
    def configured(self) -> bool:
        return bool(self.base_url and self.api_key and self.model)

    def cooling_down(self) -> bool:
        return time.monotonic() < self.failed_until

    def client(self) -> OpenAI:
        if self._client is None:
            self._client = OpenAI(
                base_url=self.base_url,
                api_key=self.api_key,
                timeout=_timeout(self.timeout_s),
                max_retries=self.max_retries,
            )
        return self._client

    def public(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "base_url": self.base_url,
            "model": self.model,
            "configured": self.configured,
            "cooling_down": self.cooling_down(),
            "last_error": self.last_error,
        }


def _timeout(total: float) -> Any:
    """Total timeout with a short connect timeout, so a dead tunnel fails fast.

    ``openai`` re-exports its HTTP library's ``Timeout`` class (httpx in 1.x/2.x,
    httpx2 in 3.x); fall back to a plain float if it is missing.
    """
    timeout_cls = getattr(openai, "Timeout", None)
    if timeout_cls is None:
        return total
    return timeout_cls(total, connect=min(10.0, total))


_TOOL_CALL_TAG = re.compile(r"<tool_call>\s*(\{.*?\})\s*</tool_call>", re.DOTALL)


def _parse_arguments(raw: str | dict | None) -> dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    if not raw:
        return {}
    try:
        val = json.loads(raw)
        return val if isinstance(val, dict) else {"value": val}
    except json.JSONDecodeError:
        return {"_unparsed": raw}


def _extract_text_tool_calls(content: str | None) -> tuple[str | None, list[ToolCall]]:
    """Recover Hermes-style ``<tool_call>{...}</tool_call>`` blocks left in the content.

    vLLM's hermes parser normally strips these, but some providers return them raw.
    """
    if not content or "<tool_call>" not in content:
        return content, []
    calls = []
    for m in _TOOL_CALL_TAG.finditer(content):
        try:
            obj = json.loads(m.group(1))
        except json.JSONDecodeError:
            continue
        args = obj.get("arguments", obj.get("parameters", {}))
        raw = args if isinstance(args, str) else json.dumps(args)
        calls.append(
            ToolCall(
                id=f"call_{uuid.uuid4().hex[:12]}",
                name=str(obj.get("name", "")),
                arguments=_parse_arguments(raw),
                raw_arguments=raw,
            )
        )
    remaining = _TOOL_CALL_TAG.sub("", content).strip() or None
    return remaining, calls


def _extract_json(text: str) -> Any:
    """Parse JSON from a model reply, tolerating code fences and surrounding prose."""
    text = text.strip()
    fence = re.search(r"```(?:json)?\s*(.*?)```", text, re.DOTALL)
    if fence:
        text = fence.group(1).strip()
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass
    starts = [i for i in (text.find("{"), text.find("[")) if i != -1]
    if not starts:
        raise ValueError("no JSON object found in reply")
    start = min(starts)
    end = max(text.rfind("}"), text.rfind("]"))
    return json.loads(text[start : end + 1])


def _schema_dict(schema: type[BaseModel] | dict[str, Any]) -> dict[str, Any]:
    if isinstance(schema, dict):
        return schema
    return schema.model_json_schema()


def _schema_name(schema: type[BaseModel] | dict[str, Any]) -> str:
    if isinstance(schema, dict):
        name = schema.get("title", "response")
    else:
        name = schema.__name__
    return re.sub(r"[^A-Za-z0-9_-]", "_", str(name))[:64] or "response"


def _schema_instruction(schema: dict[str, Any]) -> str:
    return (
        "Reply with a single JSON object and nothing else (no prose, no code fences). "
        "It must validate against this JSON schema:\n" + json.dumps(schema)
    )


def _with_system_suffix(messages: list[dict[str, Any]], extra: str) -> list[dict[str, Any]]:
    msgs = [dict(m) for m in messages]
    if msgs and msgs[0].get("role") == "system":
        msgs[0]["content"] = f"{msgs[0].get('content') or ''}\n\n{extra}".strip()
    else:
        msgs.insert(0, {"role": "system", "content": extra})
    return msgs


class LLMClient:
    """Thread-safe chat client with failover between the primary endpoint and the HF router."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self.cooldown_s = float(os.getenv("LLM_COOLDOWN_S", "60"))
        self.primary = Provider(
            name="primary",
            base_url=os.getenv("LLM_BASE_URL") or None,
            api_key=os.getenv("LLM_API_KEY") or None,
            model=os.getenv("LLM_MODEL") or DEFAULT_PRIMARY_MODEL,
            timeout_s=float(os.getenv("LLM_TIMEOUT", "60")),
            max_retries=0,
        )
        self.fallback = Provider(
            name="hf-router",
            base_url=os.getenv("HF_BASE_URL") or DEFAULT_HF_BASE_URL,
            api_key=os.getenv("HF_TOKEN") or None,
            model=os.getenv("HF_MODEL") or DEFAULT_HF_MODEL,
            timeout_s=float(os.getenv("HF_TIMEOUT", "90")),
            max_retries=1,
        )
        self._last_used: str | None = None
        self._model_cursor: dict[str, int] = {}
        # "provider/model" -> monotonic time until which a model's daily quota is used up
        self._exhausted: dict[str, float] = {}

    # ------------------------------------------------------------------ config

    @property
    def providers(self) -> list[Provider]:
        return [self.primary, self.fallback]

    def set_primary(self, base_url: str, api_key: str, model: str | None = None) -> None:
        """Point the primary provider at a different endpoint without restarting the app."""
        base_url = base_url.strip().rstrip("/")
        if not base_url.endswith("/v1"):
            base_url += "/v1"
        with self._lock:
            self.primary = Provider(
                name="primary",
                base_url=base_url,
                api_key=api_key.strip(),
                model=(model or self.primary.model).strip(),
                timeout_s=self.primary.timeout_s,
                max_retries=0,
            )
        log.info("primary LLM set to %s (%s)", base_url, self.primary.model)

    def clear_primary(self) -> None:
        with self._lock:
            self.primary = Provider(
                name="primary",
                base_url=None,
                api_key=None,
                model=self.primary.model,
                timeout_s=self.primary.timeout_s,
            )

    def health(self, probe: bool = False) -> dict[str, Any]:
        """Report which provider would serve the next request.

        With ``probe=True`` each configured provider is pinged with ``GET /models``
        (short timeout), which also refreshes the cooldown state.
        """
        probes: dict[str, Any] = {}
        if probe:
            for p in self.providers:
                if not p.configured:
                    continue
                t0 = time.monotonic()
                try:
                    p.client().with_options(timeout=10.0, max_retries=0).models.list()
                    probes[p.name] = {"ok": True, "latency_s": round(time.monotonic() - t0, 3)}
                    p.failed_until, p.last_error = 0.0, None
                except Exception as exc:  # noqa: BLE001 - report any failure
                    probes[p.name] = {"ok": False, "error": _short_error(exc)}
                    self._mark_failed(p, exc)
        active = next((p for p in self.providers if p.configured and not p.cooling_down()), None)
        if active is None:
            active = next((p for p in self.providers if p.configured), None)
        return {
            "active_provider": active.name if active else None,
            "active_model": active.model if active else None,
            "last_used_provider": self._last_used,
            "providers": [p.public() for p in self.providers],
            **({"probe": probes} if probe else {}),
        }

    # ------------------------------------------------------------------ calls

    def chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        tool_choice: str | dict[str, Any] | None = "auto",
        response_schema: type[BaseModel] | dict[str, Any] | None = None,
        temperature: float = 0.2,
        max_tokens: int | None = 1024,
        **extra: Any,
    ) -> ChatResult:
        """One chat completion with automatic failover.

        ``response_schema`` (a pydantic model class or a JSON-schema dict) asks the
        server for schema-constrained output. If a provider rejects
        ``response_format``, the call is repeated on the same provider with the
        schema written into the system prompt instead (``degraded=True``).
        """
        attempts: list[dict[str, Any]] = []
        candidates = [p for p in self.providers if p.configured]
        if not candidates:
            raise LLMError("No LLM provider configured (set LLM_BASE_URL/LLM_API_KEY or HF_TOKEN).")
        # Skip providers on cooldown unless every one of them is cooling down.
        ready = [p for p in candidates if not p.cooling_down()] or candidates

        for provider in ready:
            try:
                return self._call(
                    provider, messages, tools, tool_choice, response_schema,
                    temperature, max_tokens, extra, attempts,
                )
            except Exception as exc:  # noqa: BLE001 - every failure moves to the next provider
                attempts.append({"provider": provider.name, "error": _short_error(exc)})
                self._mark_failed(provider, exc)
                log.warning("LLM provider %s failed: %s", provider.name, _short_error(exc))
        raise LLMError(
            "All LLM providers failed: "
            + "; ".join(f"{a['provider']}: {a['error']}" for a in attempts),
            attempts,
        )

    def chat_json(
        self,
        messages: list[dict[str, Any]],
        schema: type[T],
        temperature: float = 0.0,
        max_tokens: int | None = 1024,
        **extra: Any,
    ) -> tuple[T, ChatResult]:
        """Schema-constrained completion parsed into ``schema`` (a pydantic model).

        If the reply does not parse or validate, one repair round is made: the bad
        reply and the validation error go back to the model with a request to fix it.
        Returns ``(parsed_model, last_chat_result)``.
        """
        schema_json = _schema_dict(schema)
        msgs = _with_system_suffix(messages, _schema_instruction(schema_json))
        result = self.chat(
            msgs, response_schema=schema, temperature=temperature, max_tokens=max_tokens, **extra
        )
        try:
            return self._validate(schema, result.content), result
        except (ValueError, ValidationError) as exc:
            error = _short_error(exc, 1500)
            log.info("chat_json: first reply invalid (%s), sending repair prompt", error[:200])

        repair = msgs + [
            {"role": "assistant", "content": result.content or ""},
            {
                "role": "user",
                "content": (
                    "That reply was not valid. Error:\n"
                    f"{error}\n\n"
                    "Return the corrected JSON object only, matching the schema exactly."
                ),
            },
        ]
        result2 = self.chat(
            repair, response_schema=schema, temperature=0.0, max_tokens=max_tokens, **extra
        )
        try:
            return self._validate(schema, result2.content), result2
        except (ValueError, ValidationError) as exc:
            raise LLMOutputError(
                f"Structured output failed validation after repair: {_short_error(exc, 500)}",
                result2.attempts,
            ) from exc

    # ------------------------------------------------------------------ internals

    @staticmethod
    def _validate(schema: type[T], content: str | None) -> T:
        if not content:
            raise ValueError("empty reply")
        data = _extract_json(content)
        return schema.model_validate(data)

    def _mark_failed(self, provider: Provider, exc: Exception) -> None:
        provider.last_error = _short_error(exc)
        # A 4xx that is not auth/rate-limit/not-found is a request problem, not an outage.
        if isinstance(exc, APIStatusError) and exc.status_code not in (401, 403, 404, 408, 429) \
                and exc.status_code < 500:
            return
        provider.failed_until = time.monotonic() + self.cooldown_s

    def _create_rotating(self, client: OpenAI, provider: Provider, kwargs: dict[str, Any], attempts: list[dict[str, Any]]):
        """Call the provider, rotating across its comma-separated models on rate limits.

        Free tiers (e.g. Groq) limit tokens per minute per model. When one model is
        rate limited the next one is tried; when all are, the call waits for the
        shortest retry-after the server reported and tries again."""
        models = [m.strip() for m in provider.model.split(",") if m.strip()] or [provider.model]
        start = self._model_cursor.get(provider.name, 0) % len(models)
        order = models[start:] + models[:start]
        # Free tiers count daily tokens over a rolling window, so quota comes back in
        # small steps. Wait for it up to LLM_MAX_WAIT_S, then give up with a clear error.
        deadline = time.monotonic() + float(os.getenv("LLM_MAX_WAIT_S", "1200"))
        while True:
            waits = []
            bad_tool_call: BadRequestError | None = None
            now = time.monotonic()
            live = [m for m in order if self._exhausted.get(f"{provider.name}/{m}", 0.0) <= now]
            if not live:
                soonest = min(self._exhausted[f"{provider.name}/{m}"] for m in order) - now
                if now + soonest > deadline:
                    raise LLMError(f"{provider.name}: daily quota used up on every model (next reset in about {soonest / 60:.0f} min)")
                log.info("daily quota used up on every model; waiting %.0f s", soonest)
                time.sleep(soonest + 1.0)
                continue
            for m in live:
                try:
                    resp = client.chat.completions.create(**{**kwargs, "model": m})
                    # Stay on the model that answered: consecutive agent steps share a
                    # prompt prefix, and where a server caches prompts the cache is per model.
                    self._model_cursor[provider.name] = models.index(m)
                    return resp
                except RateLimitError as exc:
                    self._model_cursor[provider.name] = (models.index(m) + 1) % len(models)
                    wait = _retry_after(exc)
                    if "per day" in str(exc).lower() or wait > 120:
                        # Daily quota, not a per-minute limit: skip this model until it resets.
                        self._exhausted[f"{provider.name}/{m}"] = time.monotonic() + wait
                        attempts.append({"provider": provider.name, "model": m, "error": "daily quota used up"})
                        continue
                    attempts.append({"provider": provider.name, "model": m, "error": "rate limited"})
                    waits.append(wait)
                except BadRequestError as exc:
                    # Some servers reject a reply whose tool call was malformed
                    # (bad JSON, missing arguments). Another model usually gets it right.
                    if "tool call" not in str(exc).lower() and "tool_use_failed" not in str(exc):
                        raise
                    attempts.append({"provider": provider.name, "model": m, "error": "malformed tool call"})
                    bad_tool_call = exc
            if not waits:
                if bad_tool_call is not None:
                    raise bad_tool_call
                continue  # every live model hit its daily quota; the check above reports it
            if time.monotonic() + min(waits) > deadline:
                raise LLMError(f"{provider.name}: every model stayed rate limited")
            time.sleep(min(max(min(waits), 2.0), 60.0))

    def _call(
        self,
        provider: Provider,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None,
        tool_choice: str | dict[str, Any] | None,
        response_schema: type[BaseModel] | dict[str, Any] | None,
        temperature: float,
        max_tokens: int | None,
        extra: dict[str, Any],
        attempts: list[dict[str, Any]],
    ) -> ChatResult:
        kwargs: dict[str, Any] = {
            "model": provider.model,
            "messages": messages,
            "temperature": temperature,
            **extra,
        }
        if max_tokens is not None:
            kwargs["max_tokens"] = max_tokens
        if tools:
            kwargs["tools"] = tools
            if tool_choice is not None:
                kwargs["tool_choice"] = tool_choice
        degraded = False
        if response_schema is not None:
            schema_json = _schema_dict(response_schema)
            kwargs["response_format"] = {
                "type": "json_schema",
                "json_schema": {"name": _schema_name(response_schema), "schema": schema_json},
            }

        client = provider.client()
        t0 = time.monotonic()
        try:
            resp = self._create_rotating(client, provider, kwargs, attempts)
        except BadRequestError as exc:
            if response_schema is None:
                raise
            # Provider does not support json_schema response_format: enforce by prompt.
            attempts.append({"provider": provider.name, "error": _short_error(exc), "retry": "schema-in-prompt"})
            kwargs.pop("response_format")
            instruction = _schema_instruction(_schema_dict(response_schema))
            if not any(instruction in str(m.get("content")) for m in messages if m.get("role") == "system"):
                kwargs["messages"] = _with_system_suffix(messages, instruction)
            degraded = True
            t0 = time.monotonic()
            resp = self._create_rotating(client, provider, kwargs, attempts)
        latency = time.monotonic() - t0

        if not resp.choices:
            raise LLMError(f"{provider.name} returned no choices")
        choice = resp.choices[0]
        msg = choice.message
        tool_calls = [
            ToolCall(
                id=tc.id or f"call_{uuid.uuid4().hex[:12]}",
                name=tc.function.name,
                arguments=_parse_arguments(tc.function.arguments),
                raw_arguments=tc.function.arguments or "{}",
            )
            for tc in (msg.tool_calls or [])
            if getattr(tc, "function", None) is not None
        ]
        content = msg.content
        if tools and not tool_calls:
            content, tool_calls = _extract_text_tool_calls(content)

        usage = {}
        if resp.usage is not None:
            usage = {
                "prompt_tokens": resp.usage.prompt_tokens or 0,
                "completion_tokens": resp.usage.completion_tokens or 0,
                "total_tokens": resp.usage.total_tokens or 0,
            }
            details = getattr(resp.usage, "prompt_tokens_details", None)
            usage["cached_tokens"] = (getattr(details, "cached_tokens", 0) or 0) if details is not None else 0
        provider.failed_until, provider.last_error = 0.0, None
        self._last_used = provider.name
        return ChatResult(
            content=content,
            tool_calls=tool_calls,
            provider=provider.name,
            model=resp.model or provider.model,
            latency_s=latency,
            usage=usage,
            finish_reason=choice.finish_reason,
            degraded=degraded,
            attempts=list(attempts),
        )


def _retry_after(exc: Exception) -> float:
    """Seconds to wait from a 429 response (Retry-After header or 'try again in Xs' text)."""
    try:
        h = exc.response.headers  # type: ignore[attr-defined]
        if h.get("retry-after"):
            return float(h["retry-after"])
    except Exception:  # noqa: BLE001
        pass
    import re as _re

    m = _re.search(r"try again in (?:(\d+)h)?(?:(\d+)m)?(?:([\d.]+)s)?", str(exc))
    if m and any(m.groups()):
        return float(m.group(1) or 0) * 3600 + float(m.group(2) or 0) * 60 + float(m.group(3) or 0)
    return 10.0


def _short_error(exc: BaseException, limit: int = 300) -> str:
    if isinstance(exc, APITimeoutError):
        text = "timeout"
    elif isinstance(exc, APIConnectionError):
        text = f"connection error: {exc.__cause__ or exc}"
    elif isinstance(exc, APIStatusError):
        text = f"HTTP {exc.status_code}: {exc.message}"
    else:
        text = f"{type(exc).__name__}: {exc}"
    return text[:limit]


# --------------------------------------------------------------------- module API

_client: LLMClient | None = None
_client_lock = threading.Lock()


def get_client() -> LLMClient:
    global _client
    with _client_lock:
        if _client is None:
            _client = LLMClient()
        return _client


def reset_client() -> None:
    """Re-read the environment on next use (mainly for tests)."""
    global _client
    with _client_lock:
        _client = None


def set_primary(base_url: str, api_key: str, model: str | None = None) -> None:
    get_client().set_primary(base_url, api_key, model)


def health(probe: bool = False) -> dict[str, Any]:
    return get_client().health(probe=probe)


def chat(
    messages: list[dict[str, Any]],
    tools: list[dict[str, Any]] | None = None,
    tool_choice: str | dict[str, Any] | None = "auto",
    response_schema: type[BaseModel] | dict[str, Any] | None = None,
    temperature: float = 0.2,
    **kwargs: Any,
) -> ChatResult:
    return get_client().chat(
        messages, tools=tools, tool_choice=tool_choice,
        response_schema=response_schema, temperature=temperature, **kwargs,
    )


def chat_json(messages: list[dict[str, Any]], schema: type[T], **kwargs: Any) -> tuple[T, ChatResult]:
    return get_client().chat_json(messages, schema, **kwargs)


__all__ = [
    "ChatResult",
    "LLMClient",
    "LLMError",
    "LLMOutputError",
    "ToolCall",
    "chat",
    "chat_json",
    "get_client",
    "health",
    "reset_client",
    "set_primary",
]
