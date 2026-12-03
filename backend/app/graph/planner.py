"""Task-graph planning: plan construction, readiness, invalidation and re-planning decisions."""
from __future__ import annotations

import copy
import json
import time
from typing import Literal

from pydantic import BaseModel, Field

from app.graph.state import Task

# Library of task types the Supervisor can plan with.
LIBRARY: dict[str, dict] = {
    "intake": {"agent": "intake", "title": "Understand the request"},
    "confirm_spec": {"agent": "human", "title": "Pharmacist confirms the case"},
    "shortage_intel": {"agent": "shortage_intel", "title": "Establish shortage status and stock position"},
    "evidence": {"agent": "evidence", "title": "Find therapeutic alternatives with evidence"},
    "safety": {"agent": "safety", "title": "Safety review of alternatives"},
    "verify_evidence": {"agent": "verifier", "title": "Check alternatives against sources"},
    "shortlist": {"agent": "human", "title": "Pharmacist approves the shortlist"},
    "supply": {"agent": "supply", "title": "Plan allocation and transfers"},
    "allocation": {"agent": "human", "title": "Pharmacist approves the allocation"},
    "comms": {"agent": "comms", "title": "Draft protocol and notifications"},
    "verify_outputs": {"agent": "verifier", "title": "Check protocol and messages against sources"},
    "messages": {"agent": "human", "title": "Pharmacist approves outgoing messages"},
    "dispatch": {"agent": "dispatch", "title": "Release approved messages to the outbox"},
}

DEFAULT_ORDER = [
    ("intake", []),
    ("confirm_spec", ["intake"]),
    ("shortage_intel", ["confirm_spec"]),
    ("evidence", ["shortage_intel"]),
    ("safety", ["evidence"]),
    ("verify_evidence", ["safety"]),
    ("shortlist", ["verify_evidence"]),
    ("supply", ["shortlist"]),
    ("allocation", ["supply"]),
    ("comms", ["allocation"]),
    ("verify_outputs", ["comms"]),
    ("messages", ["verify_outputs"]),
    ("dispatch", ["messages"]),
]

# Which task a kind of change invalidates first (everything downstream follows).
AFFECTS_TO_TASK = {
    "scope": "intake",
    "shortage": "shortage_intel",
    "candidates": "evidence",
    "safety": "safety",
    "allocation": "supply",
    "messages": "comms",
}


def make_task(tid: str, depends_on: list[str], kind: str | None = None, title: str | None = None) -> Task:
    lib = LIBRARY[kind or tid]
    return {"id": tid, "kind": kind or tid, "title": title or lib["title"], "agent": lib["agent"], "depends_on": list(depends_on),
            "status": "pending", "attempts": 0, "note": "", "result": "", "updated": time.time()}


def default_plan() -> list[Task]:
    return [make_task(t, d) for t, d in DEFAULT_ORDER]


def ready_tasks(plan: list[Task]) -> list[Task]:
    done = {t["id"] for t in plan if t["status"] in ("done", "skipped")}
    return [t for t in plan if t["status"] == "pending" and all(d in done for d in t["depends_on"])]


def descendants(plan: list[Task], tid: str) -> set[str]:
    out, frontier = set(), {tid}
    while frontier:
        nxt = {t["id"] for t in plan if set(t["depends_on"]) & frontier} - out
        out |= nxt
        frontier = nxt
    return out


def invalidate_from(plan: list[Task], tid: str, reason: str) -> tuple[list[Task], list[str]]:
    """Reset a task and everything that depends on it; untouched tasks keep their results."""
    plan = copy.deepcopy(plan)
    targets = {tid} | descendants(plan, tid)
    changed = []
    for t in plan:
        if t["id"] in targets and t["status"] in ("done", "failed", "running", "waiting", "skipped"):
            t["status"], t["note"], t["updated"] = "pending", f"re-planned: {reason}", time.time()
            changed.append(t["id"])
        elif t["id"] in targets and t["status"] == "pending":
            t["note"] = f"re-planned: {reason}"
    return plan, changed


def insert_round(plan: list[Task], reason: str) -> tuple[list[Task], list[str]]:
    """Add another evidence + safety + verification round before the shortlist gate."""
    plan = copy.deepcopy(plan)
    n = sum(1 for t in plan if t.get("kind") == "evidence") + 1
    ev, sf, vf = f"evidence_{n}", f"safety_{n}", f"verify_evidence_{n}"
    prev_verify = [t["id"] for t in plan if t.get("kind") == "verify_evidence"][-1]
    new = [
        make_task(ev, [prev_verify], "evidence", f"Find further alternatives (round {n})"),
        make_task(sf, [ev], "safety", f"Safety review (round {n})"),
        make_task(vf, [sf], "verify_evidence", f"Check alternatives against sources (round {n})"),
    ]
    for t in new:
        t["note"] = reason
    idx = next(i for i, t in enumerate(plan) if t["id"] == "shortlist")
    plan[idx:idx] = new
    plan[idx + 3]["depends_on"] = [vf]
    if plan[idx + 3]["status"] != "pending":
        plan[idx + 3]["status"] = "pending"
    for t in plan:
        if t["id"] in descendants(plan, "shortlist") and t["status"] == "done":
            t["status"] = "pending"
    return plan, [ev, sf, vf]


def set_status(plan: list[Task], tid: str, status: str, note: str | None = None, result: str | None = None) -> list[Task]:
    plan = copy.deepcopy(plan)
    for t in plan:
        if t["id"] == tid:
            t["status"] = status
            t["updated"] = time.time()
            if status == "running":
                t["attempts"] = t.get("attempts", 0) + 1
            if note is not None:
                t["note"] = note
            if result is not None:
                t["result"] = result
    return plan


def get_task(plan: list[Task], tid: str) -> Task | None:
    return next((t for t in plan if t["id"] == tid), None)


def is_dag(plan: list[Task]) -> bool:
    ids = {t["id"] for t in plan}
    if any(d not in ids for t in plan for d in t["depends_on"]):
        return False
    seen, stack = set(), set()

    def visit(tid):
        if tid in stack:
            return False
        if tid in seen:
            return True
        stack.add(tid)
        ok = all(visit(d) for d in get_task(plan, tid)["depends_on"])
        stack.discard(tid)
        seen.add(tid)
        return ok

    return all(visit(t["id"]) for t in plan)


# ------------------------------------------------------------------ LLM-facing decision schemas
class ChangeAssessment(BaseModel):
    """How a new piece of information changes the case."""

    spec_patch: dict = Field(default_factory=dict, description="Case-spec fields to update, e.g. {'allergies_or_exclusions': ['penicillin anaphylaxis']}")
    affects: Literal["scope", "shortage", "candidates", "safety", "allocation", "messages", "none"] = Field(
        description="Earliest part of the work this invalidates: scope (different drug/request), shortage (status/stock facts), "
        "candidates (any new allergy, exclusion, patient group or contraindication: alternatives must be found and checked "
        "again), safety (only re-check the same alternatives), allocation (demand, census, priorities, wards), messages "
        "(wording/recipients only), none")
    allocation_patch: dict = Field(default_factory=dict, description="Optional allocation parameters, e.g. {'demand_overrides': {'KGH-ICU': 30}}")
    reason: str


class RoundDecision(BaseModel):
    """What to do after the safety review or a rejected shortlist."""

    action: Literal["search_again", "proceed", "proceed_without_alternative"] = Field(
        description="search_again: look for more alternatives; proceed: enough usable alternatives; "
        "proceed_without_alternative: no safe alternative exists, go to rationing and escalation")
    reason: str


class InitialPlan(BaseModel):
    """The supervisor's plan rationale; tasks are drawn from the library."""

    include_tasks: list[str] = Field(description="Task ids from the library to include, in order")
    focus: str = Field(description="One or two sentences: what matters most in this case and why")
    risks: list[str] = Field(default_factory=list, description="Specific things that could change the plan")


def plan_from_selection(selection: list[str]) -> list[Task]:
    """Build a valid DAG from the supervisor's selection, keeping mandatory steps."""
    mandatory = {"intake", "confirm_spec", "shortage_intel", "supply", "allocation", "comms", "verify_outputs", "messages", "dispatch"}
    picked = set(selection) | mandatory
    if picked & {"evidence", "safety", "verify_evidence", "shortlist"}:
        # Safety rule: alternatives are never shown without an independent safety review and a source check.
        picked |= {"evidence", "safety", "verify_evidence", "shortlist"}
    chosen = [t for t, _ in DEFAULT_ORDER if t in picked]
    plan, prev = [], None
    for tid in chosen:
        plan.append(make_task(tid, [prev] if prev else []))
        prev = tid
    return plan if is_dag(plan) else default_plan()


def plan_for_llm(plan: list[Task]) -> str:
    return json.dumps([{k: t.get(k) for k in ("id", "title", "agent", "depends_on", "status", "note")} for t in plan])
