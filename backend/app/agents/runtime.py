"""Generic tool-using agent loop.

Each specialist agent gets its own system prompt, a subset of tools, and a
pydantic output model. The model works in a loop: it may call any of its tools
(the model decides which and when), sees the results, and finishes by calling a
`submit` tool whose arguments must validate against the output model. If it runs
out of steps it is asked for the structured output directly.
"""
from __future__ import annotations

import json
import time
from typing import Any, Callable, TypeVar

from pydantic import BaseModel, ValidationError

from app.graph.state import event
from app.llm import client as llm
from app.rag.index import get_index
from app.tools import REGISTRY, ToolContext, run_tool
from app.tools.base import compact

T = TypeVar("T", bound=BaseModel)


def _with_retry(fn, *args, attempts: int = 3, **kwargs):
    """Retry a model call on provider errors (timeouts, a tunnel blip) with a short back-off."""
    for i in range(attempts):
        try:
            return fn(*args, **kwargs)
        except llm.LLMOutputError:
            raise
        except llm.LLMError:
            if i == attempts - 1:
                raise
            time.sleep(8 * (i + 1))

COMMON_RULES = """You are part of Shortfall, a decision-support system used by hospital pharmacists in the Khor Health Network
(a fictional three-site network in Dubai: KGH Khor General Hospital, KCW Khor Children's and Women's Hospital, KOC Khor
Oncology and Day Surgery Centre). Network policies are documents KHN-PHA-014, KHN-PHA-022, KHN-PHA-031 and KHN-NET-003.

Rules that always apply:
- Every clinical statement (dose, contraindication, interaction, population caution, equivalence ratio, shortage status)
  must be supported by a passage you retrieved with a tool, and must cite it inline at the end of the sentence as
  [passage-id] using the exact id given, e.g. "Dose is calculated with the Calvert formula [fda:carboplatin:dosage:1]."
- Never state a dose or number that is not in a retrieved passage. If the evidence is missing, say so plainly.
- If two sources disagree, report the conflict with both citations instead of choosing silently.
- Prefer calling tools over guessing. Use a tool again with a different query if the first result is not relevant.
- Keep text short and specific. No greetings, no filler.
- When finished, call the `submit` tool exactly once with your structured result."""


def _submit_schema(model: type[BaseModel]) -> dict:
    schema = model.model_json_schema()
    defs = schema.pop("$defs", None)
    if defs:  # inline simple $refs so smaller models are not confused by them
        text = json.dumps(schema)
        for name, d in defs.items():
            text = text.replace(json.dumps({"$ref": f"#/$defs/{name}"}), json.dumps(d))
        schema = json.loads(text)
    return {
        "type": "function",
        "function": {"name": "submit", "description": "Submit your final structured result. Call once, at the end.", "parameters": schema},
    }


def lookup_chunk(ctx: ToolContext) -> Callable[[str], dict | None]:
    """Resolve a citation id. Tolerates the small id slips models make: a policy sub-clause
    ('KHN-PHA-022:s5.2' -> 'KHN-PHA-022:s5'), a chunk number that does not exist
    ('fda:x:warnings:9' -> first 'fda:x:warnings' chunk), and a tool name cited as the source."""
    import re as _re

    from app.tools import REGISTRY

    idx = get_index()

    def f(cid: str) -> dict | None:
        cid = cid.strip()
        hit = idx.get(cid) or ctx.evidence.get(cid)
        if hit:
            return hit
        if cid in REGISTRY:
            return {"id": cid, "text": ctx.case_state.get("_tool_text", ""), "title": f"output of {cid}", "source": "tool", "url": ""}
        m = _re.match(r"^(KHN-[A-Z]+-\d+:s\d+)\.\d+$", cid)
        if m and idx.get(m.group(1)):
            return idx.get(m.group(1))
        base = _re.sub(r":\d+$", "", cid)
        if base != cid or not hit:
            for key in (base, base + ":1"):
                if idx.get(key):
                    return idx.get(key)
        return None

    return f


def _collect_sources(result: Any, ctx: ToolContext, sources: dict) -> None:
    """Remember every citable passage the agent was shown, for the source list and grounding checks."""
    look = lookup_chunk(ctx)

    def walk(o):
        if isinstance(o, dict):
            cid = o.get("id")
            if isinstance(cid, str) and ":" in cid and ("text" in o or "title" in o):
                ch = look(cid)
                if ch:
                    sources[cid] = {"title": ch.get("title", ""), "url": ch.get("url", ""), "source": ch.get("source", "")}
            for k in ("citation_ids",):
                for c in o.get(k, []) or []:
                    ch = look(c)
                    if ch:
                        sources[c] = {"title": ch.get("title", ""), "url": ch.get("url", ""), "source": ch.get("source", "")}
            for v in o.values():
                walk(v)
        elif isinstance(o, list):
            for v in o:
                walk(v)

    walk(result)


def fit_context(messages: list[dict], budget_chars: int = 15000, keep_last: int = 2) -> list[dict]:
    """Keep requests inside free-tier token-per-minute limits: older tool results are shortened,
    the most recent ones are kept whole."""
    total = sum(len(str(m.get("content") or "")) for m in messages)
    if total <= budget_chars:
        return messages
    tool_idx = [i for i, m in enumerate(messages) if m.get("role") == "tool"]
    out = [dict(m) for m in messages]
    for i in tool_idx[:-keep_last]:
        c = str(out[i].get("content") or "")
        if len(c) > 500:
            out[i]["content"] = c[:500] + ' ..."(older result shortened; call the tool again if needed)"'
    return out


class AgentRun:
    def __init__(self, name: str, ctx: ToolContext, emit: Callable[[dict], None]):
        self.name = name
        self.ctx = ctx
        self.emit = emit
        self.events: list[dict] = []
        self.sources: dict[str, dict] = {}
        self.tool_calls = 0
        self.llm_calls = 0
        self.tokens = 0
        self.cached_tokens = 0
        self.providers: set[str] = set()

    def _count(self, res) -> None:
        self.llm_calls += 1
        self.providers.add(f"{res.provider}:{res.model}")
        self.tokens += int(res.usage.get("total_tokens", 0) or 0)
        self.cached_tokens += int(res.usage.get("cached_tokens", 0) or 0)

    def log(self, ev: dict) -> None:
        self.events.append(ev)
        self.emit(ev)

    def run(self, system: str, user: str, tools: list[str], output: type[T], max_steps: int = 7, temperature: float = 0.1) -> T:
        schemas = [REGISTRY[t].schema() for t in tools] + [_submit_schema(output)]
        messages: list[dict[str, Any]] = [
            {"role": "system", "content": COMMON_RULES + "\n\n" + system},
            {"role": "user", "content": user},
        ]
        nudged = False
        for step in range(max_steps):
            res = _with_retry(llm.chat, fit_context(messages), tools=schemas, tool_choice="auto", temperature=temperature, max_tokens=1200)
            self._count(res)
            if res.content and res.content.strip() and res.tool_calls:
                self.log(event("thought", self.name, res.content.strip()[:600]))
            if not res.tool_calls:
                if res.content and res.content.strip():
                    self.log(event("thought", self.name, res.content.strip()[:600]))
                messages.append(res.assistant_message())
                messages.append({"role": "user", "content": "Continue: call a tool, or call `submit` with your structured result."})
                if nudged:
                    break
                nudged = True
                continue
            messages.append(res.assistant_message())
            for tc in res.tool_calls:
                if tc.name == "submit":
                    try:
                        out = output.model_validate(tc.arguments)
                        self.log(event("submit", self.name, "", output=out.model_dump()))
                        return out
                    except ValidationError as exc:
                        messages.append({"role": "tool", "tool_call_id": tc.id, "content": f"submit rejected, fix and resubmit: {str(exc)[:800]}"})
                        self.log(event("note", self.name, "Structured result did not validate; asked the model to fix it."))
                        continue
                self.tool_calls += 1
                self.log(event("tool_call", self.name, "", tool=tc.name, args=tc.arguments))
                env = run_tool(tc.name, tc.arguments, self.ctx)
                if env.get("ok"):
                    _collect_sources(env["result"], self.ctx, self.sources)
                self.log(event("tool_result", self.name, "", tool=tc.name, ok=env.get("ok"), latency_ms=env.get("latency_ms"),
                               error=env.get("error"), approval_required=env.get("approval_required", False),
                               result=env.get("result") if env.get("ok") else None))
                messages.append({"role": "tool", "tool_call_id": tc.id, "content": compact(env)})
        # Out of steps: ask for the structured result directly.
        self.log(event("note", self.name, "Step budget reached; requesting final structured result."))
        messages.append({"role": "user", "content": "Stop calling tools. Produce your final result now from what you have gathered."})
        out, res = _with_retry(llm.chat_json, fit_context(messages), output, max_tokens=1800)
        self._count(res)
        self.log(event("submit", self.name, "", output=out.model_dump()))
        return out

    def ask_json(self, system: str, user: str, output: type[T], temperature: float = 0.0) -> T:
        messages = [{"role": "system", "content": COMMON_RULES + "\n\n" + system}, {"role": "user", "content": user}]
        t0 = time.time()
        out, res = _with_retry(llm.chat_json, messages, output, temperature=temperature, max_tokens=1800)
        self._count(res)
        self.log(event("llm", self.name, "", latency_s=round(time.time() - t0, 2)))
        return out
