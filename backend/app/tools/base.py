"""Tool registry, execution context, retries and fault injection."""
from __future__ import annotations

import json
import time
import traceback
from dataclasses import dataclass, field
from typing import Any, Callable

import httpx


class ToolError(Exception):
    """A tool failed in a way the agent should see and react to."""


class ApprovalRequired(ToolError):
    """The action has external consequences and has not been approved."""


@dataclass
class ToolContext:
    case_id: str
    faults: set[str] = field(default_factory=set)  # e.g. {"openfda", "rxnav"}
    evidence: dict[str, dict] = field(default_factory=dict)  # runtime chunks (live API results)
    approved_messages: set[str] = field(default_factory=set)
    outbox: list[dict] = field(default_factory=list)
    drafts: dict[str, dict] = field(default_factory=dict)
    emit: Callable[[dict], None] = lambda e: None
    case_state: dict = field(default_factory=dict)

    def register_evidence(self, chunk: dict) -> str:
        self.evidence[chunk["id"]] = chunk
        return chunk["id"]

    def check_fault(self, service: str) -> None:
        if service in self.faults:
            raise ToolError(f"{service} unavailable (simulated outage: connection timed out)")


@dataclass
class Tool:
    name: str
    description: str
    parameters: dict
    fn: Callable[..., Any]
    external: bool = False  # talks to a third-party service

    def schema(self) -> dict:
        return {"type": "function", "function": {"name": self.name, "description": self.description, "parameters": self.parameters}}


REGISTRY: dict[str, Tool] = {}


def tool(name: str, description: str, parameters: dict, external: bool = False):
    def deco(fn):
        REGISTRY[name] = Tool(name, description, parameters, fn, external)
        return fn

    return deco


def run_tool(name: str, args: dict, ctx: ToolContext) -> dict:
    """Execute a tool and return a JSON-serialisable result envelope. Never raises."""
    t0 = time.time()
    if name not in REGISTRY:
        return {"ok": False, "error": f"unknown tool '{name}'", "latency_ms": 0}
    t = REGISTRY[name]
    try:
        result = t.fn(ctx, **(args or {}))
        env = {"ok": True, "result": result}
    except ApprovalRequired as exc:
        env = {"ok": False, "error": str(exc), "approval_required": True}
    except ToolError as exc:
        env = {"ok": False, "error": str(exc)}
    except TypeError as exc:
        env = {"ok": False, "error": f"bad arguments for {name}: {exc}"}
    except Exception as exc:  # defensive: surface, do not crash the graph
        env = {"ok": False, "error": f"{type(exc).__name__}: {exc}", "trace": traceback.format_exc(limit=2)}
    env["latency_ms"] = int((time.time() - t0) * 1000)
    return env


def compact(obj: Any, limit: int = 6000) -> str:
    """Serialise a tool result for the model, trimming very long payloads."""
    s = json.dumps(obj, ensure_ascii=False, default=str)
    if len(s) > limit:
        s = s[:limit] + ' ..."(truncated)"'
    return s


_http = httpx.Client(timeout=12, headers={"User-Agent": "shortfall/1.0"})


def http_get_json(url: str, params: dict | None = None, retries: int = 2) -> dict | None:
    last = None
    for attempt in range(retries + 1):
        try:
            r = _http.get(url, params=params)
            if r.status_code == 404:
                return None
            if r.status_code in (429, 500, 502, 503, 504):
                last = f"HTTP {r.status_code}"
                time.sleep(1.5 * (attempt + 1))
                continue
            r.raise_for_status()
            return r.json()
        except (httpx.HTTPError, ValueError) as exc:
            last = str(exc)
            time.sleep(1.0 * (attempt + 1))
    raise ToolError(f"request to {url.split('/')[2]} failed after {retries + 1} attempts: {last}")
