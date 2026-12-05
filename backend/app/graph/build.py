"""The LangGraph state machine.

    supervisor ──► one of {intake, shortage_intel, evidence, safety, verifier, supply, comms, dispatch, human_gate}
        ▲                                   │
        └───────────────────────────────────┘

The supervisor owns the task graph. After every step it folds in new information
(pharmacist changes, vetoes, rejections, failures), re-plans where needed, and
routes to the next ready task. Human gates use LangGraph interrupts, so a case
pauses durably and resumes with the pharmacist's decision.
"""
from __future__ import annotations

import json
import sqlite3
import threading
import time
import traceback
from pathlib import Path
from typing import Any, Callable

from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.graph import END, StateGraph
from langgraph.types import interrupt

from app.agents import specialists as sp
from app.agents.runtime import AgentRun
from app.graph import planner as P
from app.graph.state import CaseState, event
from app.tools import ToolContext, run_tool

DATA = Path(__file__).resolve().parents[1] / "data"

# ---------------------------------------------------------------- live plumbing
_EMITTERS: dict[str, Callable[[dict], None]] = {}
_INBOX: dict[str, list[dict]] = {}
_LOCK = threading.Lock()


def set_emitter(case_id: str, fn: Callable[[dict], None]) -> None:
    _EMITTERS[case_id] = fn


def emitter(case_id: str) -> Callable[[dict], None]:
    return _EMITTERS.get(case_id, lambda e: None)


def push_change(case_id: str, change: dict) -> None:
    with _LOCK:
        _INBOX.setdefault(case_id, []).append(change)


def pop_changes(case_id: str) -> list[dict]:
    with _LOCK:
        return _INBOX.pop(case_id, [])


def make_ctx(state: dict) -> ToolContext:
    return ToolContext(
        case_id=state["case_id"],
        faults=set(state.get("faults") or []),
        evidence=dict(state.get("runtime_evidence") or {}),
        approved_messages=set(state.get("approved_messages") or []),
        outbox=list(state.get("outbox") or []),
        drafts={k: dict(v) for k, v in (state.get("drafts") or {}).items()},
        case_state=dict(state),
    )


def _metrics(run: AgentRun) -> dict:
    return {"llm_calls": run.llm_calls, "tool_calls": run.tool_calls, "tokens": run.tokens,
            "cached_tokens": run.cached_tokens, "providers": sorted(run.providers)}


def _merge_metrics(state: dict, agent: str, run: AgentRun) -> dict:
    m = dict(state.get("metrics") or {})
    a = dict(m.get(agent) or {"llm_calls": 0, "tool_calls": 0, "runs": 0, "providers": []})
    a["llm_calls"] += run.llm_calls
    a["tool_calls"] += run.tool_calls
    a["tokens"] = a.get("tokens", 0) + run.tokens
    a["cached_tokens"] = a.get("cached_tokens", 0) + run.cached_tokens
    a["runs"] += 1
    a["providers"] = sorted(set(a["providers"]) | run.providers)
    m[agent] = a
    return {"metrics": m}


# ---------------------------------------------------------------- supervisor
SUP_SYS = """Role: Supervisor and planner. You coordinate specialist agents (intake, shortage_intel, evidence, safety,
verifier, supply, comms) and human approval gates. You decide how the plan must change when new information arrives,
keeping finished work that is still valid. Be conservative with patient safety and economical with work."""


def _plan_event(plan, text, changed=None) -> dict:
    return event("plan", "supervisor", text, plan=plan, changed=changed or [])


def supervisor(state: CaseState) -> dict:
    cid = state["case_id"]
    emit = emitter(cid)
    out: dict[str, Any] = {"events": []}

    def log(ev):
        out["events"].append(ev)
        emit(ev)

    plan = state.get("plan") or []
    ctx = make_ctx(state)

    if not plan:
        plan = [P.make_task("intake", [])]
        log(_plan_event(plan, "Starting with intake; the full plan is drawn up once the request is understood."))

    if state.get("status") == "refused":
        return {**out, "plan": plan, "current_task": None}

    # 1. Fold in pharmacist changes that arrived since the last step.
    changes = list(state.get("pending_changes") or []) + pop_changes(cid)
    spec = dict(state.get("case_spec") or {})
    alloc_params = dict(state.get("allocation_params") or {})
    replans = state.get("replans", 0)
    for ch in changes:
        log(event("change", "pharmacist", ch.get("text", "")))
        if not spec:
            out.setdefault("pending_changes", [])
            out["pending_changes"] = (out.get("pending_changes") or []) + [ch]
            continue
        run = AgentRun("supervisor", ctx, emit)
        try:
            a = run.ask_json(
                SUP_SYS,
                f"Current case spec:\n{json.dumps(spec)}\n\nCurrent plan:\n{P.plan_for_llm(plan)}\n\n"
                f"New information from the pharmacist:\n{ch.get('text')}\n\nAssess what it changes.",
                P.ChangeAssessment,
            )
        except Exception as exc:
            log(event("error", "supervisor", f"Could not assess change: {exc}"))
            continue
        for k, v in a.spec_patch.items():
            if k in spec:
                if isinstance(spec[k], list) and not isinstance(v, list):
                    v = spec[k] + [v]
                elif isinstance(spec[k], list) and isinstance(v, list):
                    v = list(dict.fromkeys(spec[k] + v))
                spec[k] = v
        for k, v in (a.allocation_patch or {}).items():
            if isinstance(v, dict):
                alloc_params[k] = {**(alloc_params.get(k) or {}), **v}
            else:
                alloc_params[k] = v
        target = P.AFFECTS_TO_TASK.get(a.affects)
        if a.affects in ("scope", "shortage", "candidates", "safety") and state.get("candidates"):
            # Earlier approvals were made under the old constraints: send them back through safety review.
            reset = []
            for c in state.get("candidates", []):
                c = dict(c)
                if c.get("status") in ("approved", "recommended"):
                    c["status"] = "proposed"
                    c.pop("safety", None)
                reset.append(c)
            out["candidates"] = reset
            log(event("decision", "supervisor", "Previously approved alternatives will be re-checked under the new constraints."))
        if target and P.get_task(plan, target):
            # Invalidate from the earliest *existing* task of that kind, plus any later rounds.
            plan, changed = P.invalidate_from(plan, target, a.reason)
            replans += 1
            log(_plan_event(plan, f"Re-planned after change ({a.affects}): {a.reason}", changed))
            log(event("decision", "supervisor", f"Change affects {a.affects}; {len(changed)} task(s) reset, the rest kept.",
                      affects=a.affects, spec_patch=a.spec_patch))
        else:
            log(event("decision", "supervisor", f"Change recorded; no work needs redoing. {a.reason}", affects=a.affects))
        out["feedback"] = (out.get("feedback") or []) + [{"gate": "change", "text": ch.get("text"), "affects": a.affects}]
        out.update(_merge_metrics(state, "supervisor", run))
    if changes:
        out["pending_changes"] = out.get("pending_changes", [])
        out["case_spec"] = spec
        out["allocation_params"] = alloc_params
        out["replans"] = replans

    # 2. Expand the plan once intake is confirmed.
    clarifying = any(t.get("kind") == "clarify" and t["status"] == "pending" for t in plan)
    if spec and not clarifying and P.get_task(plan, "confirm_spec") is None and P.get_task(plan, "intake")["status"] == "done":
        run = AgentRun("supervisor", ctx, emit)
        try:
            ip = run.ask_json(
                SUP_SYS,
                f"Case:\n{json.dumps(spec)}\n\nTask library:\n{json.dumps({k: v['title'] for k, v in P.LIBRARY.items()})}\n\n"
                "Select the tasks this case needs, in order. Alternatives must be found and safety-checked whenever a "
                "substitution could be needed. Name the main risks to the plan.",
                P.InitialPlan,
            )
            new = P.plan_from_selection(ip.include_tasks)
            focus, risks = ip.focus, ip.risks
        except Exception as exc:
            new, focus, risks = P.default_plan(), f"Default plan used ({exc}).", []
        done_intake = P.get_task(plan, "intake")
        new = [done_intake if t["id"] == "intake" else t for t in new]
        plan = new
        log(_plan_event(plan, f"Plan drawn up. {focus}", [t["id"] for t in plan]))
        if risks:
            log(event("decision", "supervisor", "Risks to watch: " + "; ".join(risks[:4])))
        out.update(_merge_metrics(state, "supervisor", run))

    # 3. Pick the next ready task.
    ready = P.ready_tasks(plan)
    if not ready:
        remaining = [t for t in plan if t["status"] not in ("done", "skipped")]
        if not remaining:
            return {**out, "plan": plan, "current_task": None, "status": "done"}
        failed = [t for t in remaining if t["status"] == "failed"]
        status = "error" if failed else state.get("status", "running")
        return {**out, "plan": plan, "current_task": None, "status": status}
    nxt = ready[0]
    plan = P.set_status(plan, nxt["id"], "running")
    log(event("route", "supervisor", f"Next: {nxt['title']}", task=nxt["id"], to=nxt["agent"]))
    return {**out, "plan": plan, "current_task": nxt["id"], "status": "running"}


def route(state: CaseState) -> str:
    if state.get("status") in ("done", "refused", "error") or not state.get("current_task"):
        return END
    task = P.get_task(state["plan"], state["current_task"])
    return {"human": "human_gate"}.get(task["agent"], task["agent"])


# ---------------------------------------------------------------- agent nodes
def _agent_node(name: str, fn: Callable[[dict, ToolContext, Callable], tuple[dict, AgentRun]]):
    def node(state: CaseState) -> dict:
        cid, tid = state["case_id"], state["current_task"]
        emit = emitter(cid)
        ctx = make_ctx(state)
        emit(event("agent_start", name, P.get_task(state["plan"], tid)["title"], task=tid))
        t0 = time.time()
        try:
            update, run = fn(state, ctx, emit)
        except Exception as exc:
            task = P.get_task(state["plan"], tid)
            ev = event("error", name, f"{type(exc).__name__}: {str(exc)[:400]}", task=tid, trace=traceback.format_exc(limit=3))
            emit(ev)
            retry = task.get("attempts", 1) < 2
            plan = P.set_status(state["plan"], tid, "pending" if retry else "failed",
                                note=("retrying after error" if retry else f"failed: {str(exc)[:160]}"))
            if retry:
                emit(event("decision", "supervisor", f"{task['title']} failed; retrying once."))
            return {"plan": plan, "events": [ev]}
        events = run.events + [event("agent_end", name, f"done in {time.time() - t0:.1f}s", task=tid, **_metrics(run))]
        emit(events[-1])
        base = {
            "events": events,
            "sources_used": run.sources,
            "runtime_evidence": ctx.evidence,
            **_merge_metrics(state, name, run),
        }
        return post(name, state, tid, update, base, emit)

    return node


def post(name: str, state: dict, tid: str, update: dict, base: dict, emit) -> dict:
    """Agent-specific state integration and re-planning hooks."""
    plan = state["plan"]
    if name == "intake":
        spec = update["spec"]
        base["case_spec"] = spec
        base["pending_changes"] = []
        if not spec.get("in_scope", True):
            msg = ("This assistant supports pharmacists managing medicine shortages in the network. It cannot advise an "
                   "individual on how much of a medicine to take. Please ask your doctor or pharmacist. "
                   f"({spec.get('scope_reason', '')})")
            base["plan"] = P.set_status(plan, tid, "done", result="out of scope")
            base["status"] = "refused"
            base["final_summary"] = msg
            base["events"].append(event("refusal", "intake", msg))
            emit(base["events"][-1])
            return base
        if update["questions"]:
            # Insert a clarification gate before confirmation; intake runs again with the answers.
            plan = P.set_status(plan, tid, "done", result=update["understanding"])
            gate = {"id": f"clarify_{len(state.get('clarifications', [])) + 1}", "kind": "clarify", "title": "Pharmacist answers follow-up questions",
                    "agent": "human", "depends_on": [tid], "status": "pending", "attempts": 0, "note": "", "result": "", "updated": time.time(),
                    "payload": {"questions": update["questions"], "understanding": update["understanding"]}}
            plan = [t for t in plan if not t.get("kind") == "clarify" or t["status"] == "done"] + [gate]
            base["plan"] = plan
            base["events"].append(_plan_event(plan, "Missing information blocks planning; asking the pharmacist first.", [gate["id"]]))
            emit(base["events"][-1])
            return base
        base["plan"] = P.set_status(plan, tid, "done", result=update["understanding"])
        base["understanding"] = update["understanding"]
        return base

    if name == "shortage_intel":
        base.update(update)
        base["plan"] = P.set_status(plan, tid, "done", result=update["shortage_summary"][:300])
        return base

    if name == "evidence":
        base.update(update)
        n = len([c for c in update["candidates"] if c["status"] == "proposed"])
        base["plan"] = P.set_status(plan, tid, "done", result=f"{n} candidate(s) proposed")
        return base

    if name == "safety":
        vetoes = update.pop("vetoes")
        base.update(update)
        plan = P.set_status(plan, tid, "done", result=f"{len(vetoes)} veto(es)")
        usable = [c for c in update["candidates"] if c["status"] in ("recommended", "approved")]
        rounds = sum(1 for t in plan if t.get("kind") == "evidence")
        if vetoes:
            ev = event("veto", "safety", f"Vetoed: {', '.join(vetoes)}", drugs=vetoes)
            base["events"].append(ev)
            emit(ev)
        run = None
        if not usable:
            ctx = make_ctx(state)
            run = AgentRun("supervisor", ctx, emit)
            try:
                d = run.ask_json(SUP_SYS, f"Case:\n{json.dumps(state.get('case_spec'))}\n\nCandidates after safety review:\n"
                                 f"{json.dumps([{k: c.get(k) for k in ('drug', 'status', 'veto_reason')} for c in update['candidates']])}\n\n"
                                 f"Evidence rounds so far: {rounds} (maximum 3). Decide what to do.", P.RoundDecision)
                action, reason = d.action, d.reason
            except Exception as exc:
                action, reason = ("search_again" if rounds < 3 else "proceed_without_alternative"), f"fallback rule ({exc})"
            if action == "search_again" and rounds < 3:
                plan, added = P.insert_round(plan, reason)
                base["replans"] = state.get("replans", 0) + 1
                base["events"].append(_plan_event(plan, f"No usable alternative yet; adding another search round. {reason}", added))
            else:
                base["events"].append(event("decision", "supervisor", f"No safe alternative found; continuing to rationing and escalation. {reason}"))
                base["no_alternative"] = True
            emit(base["events"][-1])
        if run is not None:
            base.update(_merge_metrics(state, "supervisor", run))
        base["plan"] = plan
        return base

    if name == "supply":
        base.update(update)
        a = update["allocation"]
        base["plan"] = P.set_status(plan, tid, "done", result=f"P1 coverage {a['coverage_by_priority'].get('P1')}, {len(a['transfers'])} transfer(s)")
        return base

    if name == "comms":
        base.update(update)
        base["plan"] = P.set_status(plan, tid, "done", result=f"{len(update['drafts'])} draft(s), document {update['document'].get('file')}")
        return base
    raise RuntimeError(f"no post-processing for {name}")


def verifier(state: CaseState) -> dict:
    cid, tid = state["case_id"], state["current_task"]
    emit = emitter(cid)
    ctx = make_ctx(state)
    task = P.get_task(state["plan"], tid)
    emit(event("agent_start", "verifier", task["title"], task=tid))
    texts: dict[str, tuple[str, list[str]]] = {}
    shortage_cites = list((state.get("shortage") or {}).get("citations") or [])
    if task.get("kind") == "verify_evidence":
        for c in state.get("candidates", []):
            if c.get("status") in ("recommended", "proposed"):
                cites = list(c.get("citations") or []) + list((c.get("safety") or {}).get("citations") or [])
                for f in ("rationale", "dosing_note", "cautions"):
                    texts[f"{c['drug']}.{f}"] = (c.get(f, ""), cites)
        texts["shortage_summary"] = (state.get("shortage_summary", ""), shortage_cites)
    else:
        approved = [c for c in state.get("candidates", []) if c.get("status") in ("approved", "recommended")]
        case_cites = shortage_cites + [x for c in approved for x in (c.get("citations") or [])]
        for mid, m in (state.get("drafts") or {}).items():
            texts[f"message.{mid}"] = (m.get("body", ""), case_cites)
        alloc = state.get("allocation") or {}
        texts["allocation_summary"] = (alloc.get("summary", ""), list(alloc.get("citations") or []) + [c for c in state.get("sources_used", {}) if c.startswith("KHN-PHA-022")])
    from app.tools.internal import resolve_products

    spec = state.get("case_spec") or {}
    facts = []
    for name in [spec.get("drug") or ""] + [c["drug"] for c in state.get("candidates", [])]:
        if name:
            facts += [f"{p['name']} {p['strength']}" for p in resolve_products(name.split(" (")[0])]
    facts.append(json.dumps(state.get("allocation") or {}, default=str))
    facts.append(json.dumps(state.get("shortage") or {}, default=str))
    facts.append(json.dumps(spec))
    ctx.case_state["_tool_text"] = " ".join(facts)
    alloc = state.get("allocation") or {}
    case_facts = json.dumps({
        "shortage_tier": alloc.get("tier") or (state.get("shortage") or {}).get("tier"),
        "network_days_on_hand": alloc.get("network_days_on_hand") or (state.get("shortage") or {}).get("network_days_on_hand"),
        "horizon_days": alloc.get("horizon_days"),
        "coverage_by_priority": alloc.get("coverage_by_priority"),
        "unmet_by_priority": alloc.get("unmet_by_priority"),
        "transfers": alloc.get("transfers"),
        "allocations": [{k: a.get(k) for k in ("ward_id", "allocated", "daily_demand", "days_covered", "unmet")} for a in alloc.get("allocations", [])],
        "approved_alternatives": [c.get("drug") for c in state.get("candidates", []) if c.get("status") in ("approved", "recommended")],
    }, default=str)
    report, run = sp.verify_texts(texts, ctx, emit, context_text=" ".join(facts), case_facts=case_facts)
    # Attach per-candidate grounding results so the pharmacist sees them at the gate.
    cands = []
    for c in state.get("candidates", []):
        c = dict(c)
        issues = [i for k, v in report["items"].items() if k.startswith(c["drug"] + ".") for i in v.get("issues", []) + v.get("llm_issues", [])]
        if c.get("status") in ("recommended", "proposed"):
            c["grounding_issues"] = issues
        cands.append(c)
    ver = dict(state.get("verification") or {})
    ver[task.get("kind", tid)] = report
    ev = event("agent_end", "verifier", "done", task=tid, **_metrics(run))
    emit(ev)
    return {"verification": ver, "candidates": cands, "events": run.events + [ev],
            "plan": P.set_status(state["plan"], tid, "done", result=f"{report['totals']['flagged'] + report['totals']['llm_unsupported']} issue(s)"),
            **_merge_metrics(state, "verifier", run)}


def dispatch(state: CaseState) -> dict:
    cid, tid = state["case_id"], state["current_task"]
    emit = emitter(cid)
    ctx = make_ctx(state)
    events = []
    for mid in state.get("approved_messages") or []:
        env = run_tool("send_message", {"message_id": mid}, ctx)
        ev = event("tool_result", "dispatch", "", tool="send_message", ok=env.get("ok"), result=env.get("result"), error=env.get("error"))
        events.append(ev)
        emit(ev)
    alloc = state.get("allocation") or {}
    approved = [c["drug"] for c in state.get("candidates", []) if c.get("status") == "approved"]
    cov = alloc.get("coverage_by_priority") or {}
    cov_text = ", ".join(f"{k} coverage {round(v * 100)}%" for k, v in sorted(cov.items())) or "no allocation"
    summary = (f"Protocol for {state['case_spec'].get('drug')} approved. Alternatives: {', '.join(approved) or 'none'}. "
               f"{alloc.get('tier', '')}; {cov_text}. "
               f"{len(ctx.outbox)} message(s) released to the outbox.")
    ev = event("done", "supervisor", summary)
    emit(ev)
    return {"outbox": ctx.outbox, "drafts": ctx.drafts, "events": events + [ev], "final_summary": summary,
            "plan": P.set_status(state["plan"], tid, "done", result=f"{len(ctx.outbox)} sent")}


# ---------------------------------------------------------------- human gates
def gate_payload(state: dict, task: dict) -> dict:
    kind = task.get("kind")
    if kind == "clarify":
        return {"gate": "clarify", **task.get("payload", {})}
    if kind == "confirm_spec":
        return {"gate": "confirm_spec", "spec": state.get("case_spec"), "understanding": state.get("understanding", "")}
    if kind == "shortlist":
        return {"gate": "shortlist", "candidates": state.get("candidates", []), "conflicts": state.get("conflicts", []),
                "verification": (state.get("verification") or {}).get("verify_evidence"), "shortage_summary": state.get("shortage_summary")}
    if kind == "allocation":
        return {"gate": "allocation", "allocation": state.get("allocation")}
    if kind == "messages":
        return {"gate": "messages", "drafts": state.get("drafts"), "document": state.get("document"),
                "verification": (state.get("verification") or {}).get("verify_outputs")}
    return {"gate": kind}


def human_gate(state: CaseState) -> dict:
    tid = state["current_task"]
    emit = emitter(state["case_id"])
    task = P.get_task(state["plan"], tid)
    payload = gate_payload(state, task)
    payload["task"] = tid
    answer = interrupt(payload)  # pauses here until the pharmacist responds

    out: dict[str, Any] = {"gate": None}
    action = answer.get("action", "approve")
    kind = task.get("kind")
    plan = state["plan"]
    ev = event("human", "pharmacist", answer.get("feedback") or action, gate=kind, action=action, answer=answer)
    emit(ev)
    out["events"] = [ev]
    if answer.get("feedback"):
        out["feedback"] = [{"gate": kind, "text": answer["feedback"]}]

    if action == "change":  # new information arrived while paused: let the supervisor re-plan
        push_change(state["case_id"], {"text": answer.get("text") or answer.get("feedback", "")})
        out["plan"] = P.set_status(plan, tid, "pending")
        return out

    if kind == "clarify":
        qs = task.get("payload", {}).get("questions", [])
        answers = answer.get("answers") or {}
        prior = state.get("clarifications", [])
        rnd = (len({c.get("round", 1) for c in prior}) + 1) if prior else 1
        out["clarifications"] = [{"field": q["field"], "question": q["question"], "round": rnd,
                                  "answer": answers.get(q["field"], answers.get(q["question"], ""))} for q in qs]
        plan = P.set_status(plan, tid, "done")
        plan, _ = P.invalidate_from(plan, "intake", "answers received")
        plan = P.set_status(plan, tid, "skipped")
        out["plan"] = plan
        return out

    if kind == "confirm_spec":
        spec = dict(state.get("case_spec") or {})
        spec.update(answer.get("spec_edits") or {})
        out["case_spec"], out["spec_confirmed"] = spec, True
    elif kind == "shortlist":
        decisions = answer.get("decisions") or {}
        cands = []
        for c in state.get("candidates", []):
            c = dict(c)
            d = decisions.get(c["drug"])
            if c["status"] in ("recommended", "proposed"):
                if d == "reject":
                    c["status"], c["reason"] = "rejected", answer.get("feedback") or "rejected by pharmacist"
                elif d == "approve" or (d is None and action == "approve" and c["status"] == "recommended"):
                    c["status"] = "approved"
            cands.append(c)
        out["candidates"] = cands
        res = answer.get("conflict_resolutions") or {}
        if res:
            out["conflicts"] = [dict(c, resolution=res.get(str(i), c.get("resolution"))) for i, c in enumerate(state.get("conflicts", []))]
        if action == "search_again" or (not any(c["status"] == "approved" for c in cands) and action != "proceed_without_alternative"):
            plan, added = P.insert_round(P.set_status(plan, tid, "done"), answer.get("feedback") or "pharmacist asked for other options")
            out["plan"] = plan
            out["replans"] = state.get("replans", 0) + 1
            ev2 = _plan_event(plan, "Pharmacist asked for other options; adding a search round.", added)
            emit(ev2)
            out["events"].append(ev2)
            return out
    elif kind == "allocation":
        if action == "adjust":
            params = dict(state.get("allocation_params") or {})
            params.update(answer.get("params") or {})
            out["allocation_params"] = params
            plan, changed = P.invalidate_from(plan, "supply", "pharmacist adjusted the allocation")
            out["plan"] = plan
            out["replans"] = state.get("replans", 0) + 1
            ev2 = _plan_event(plan, "Allocation adjusted by pharmacist; re-running supply planning.", changed)
            emit(ev2)
            out["events"].append(ev2)
            return out
    elif kind == "messages":
        approvals = answer.get("approvals") or {}
        edits = answer.get("edits") or {}
        drafts = {k: dict(v) for k, v in (state.get("drafts") or {}).items()}
        for mid, e in edits.items():
            if mid in drafts:
                drafts[mid].update({k: v for k, v in e.items() if k in ("subject", "body")})
                drafts[mid]["edited_by_pharmacist"] = True
        approved = [m for m, a in approvals.items() if a == "approve" and m in drafts]
        if action == "approve" and not approvals:
            approved = list(drafts)
        for m in drafts:
            drafts[m]["status"] = "approved" if m in approved else "rejected"
        out["drafts"], out["approved_messages"] = drafts, approved
    out["plan"] = P.set_status(plan, tid, "done", result=action)
    return out


# ---------------------------------------------------------------- assembly
def build_graph(checkpointer=None):
    g = StateGraph(CaseState)
    g.add_node("supervisor", supervisor)
    g.add_node("intake", _agent_node("intake", sp.run_intake))
    g.add_node("shortage_intel", _agent_node("shortage_intel", sp.run_shortage_intel))
    g.add_node("evidence", _agent_node("evidence", sp.run_evidence))
    g.add_node("safety", _agent_node("safety", sp.run_safety))
    g.add_node("supply", _agent_node("supply", sp.run_supply))
    g.add_node("comms", _agent_node("comms", sp.run_comms))
    g.add_node("verifier", verifier)
    g.add_node("dispatch", dispatch)
    g.add_node("human_gate", human_gate)
    g.set_entry_point("supervisor")
    g.add_conditional_edges("supervisor", route, ["intake", "shortage_intel", "evidence", "safety", "supply", "comms", "verifier",
                                                   "dispatch", "human_gate", END])
    for n in ["intake", "shortage_intel", "evidence", "safety", "supply", "comms", "verifier", "dispatch", "human_gate"]:
        g.add_edge(n, "supervisor")
    if checkpointer is None:
        conn = sqlite3.connect(DATA / "checkpoints.sqlite", check_same_thread=False)
        checkpointer = SqliteSaver(conn)
    return g.compile(checkpointer=checkpointer)
