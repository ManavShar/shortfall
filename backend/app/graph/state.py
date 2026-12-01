"""Shared case state passed between agents."""
from __future__ import annotations

import operator
import time
from typing import Annotated, Any, Literal, TypedDict

from pydantic import BaseModel, Field

TaskStatus = Literal["pending", "running", "done", "failed", "invalidated", "skipped", "waiting"]
AGENTS = ["intake", "shortage_intel", "evidence", "safety", "supply", "comms", "verifier", "human"]


class CaseSpec(BaseModel):
    """What the pharmacist is asking for, as understood by the Intake agent."""

    in_scope: bool = Field(True, description="False if this is not a pharmacist shortage-management request (e.g. a patient asking for dosing advice)")
    scope_reason: str = ""
    drug: str | None = Field(None, description="Generic name of the medicine in shortage")
    strength: str | None = None
    form: str | None = Field(None, description="e.g. oral suspension, capsule, vial, prefilled syringe")
    route: str | None = None
    product_ids: list[str] = Field(default_factory=list, description="Matching inventory product ids, if known")
    sites: list[str] = Field(default_factory=list, description="Site codes affected (KGH, KCW, KOC); empty = all")
    patient_groups: list[str] = Field(default_factory=list, description="e.g. paediatric, adult oncology curative-intent, ICU")
    allergies_or_exclusions: list[str] = Field(default_factory=list)
    renal_or_hepatic_notes: str | None = None
    expected_duration_days: float | None = None
    goals: list[str] = Field(default_factory=list, description="What the pharmacist wants produced")
    additional_shortages: list[str] = Field(default_factory=list, description="Other medicines short at the same time")


class Task(TypedDict, total=False):
    id: str
    title: str
    agent: str
    depends_on: list[str]
    status: TaskStatus
    attempts: int
    note: str
    result: str
    updated: float


def event(kind: str, agent: str, text: str = "", **data: Any) -> dict:
    return {"ts": time.time(), "kind": kind, "agent": agent, "text": text, **data}


def merge_dict(a: dict | None, b: dict | None) -> dict:
    out = dict(a or {})
    out.update(b or {})
    return out


class CaseState(TypedDict, total=False):
    case_id: str
    request: str
    clarifications: Annotated[list[dict], operator.add]
    case_spec: dict
    spec_confirmed: bool
    status: str  # running | awaiting_human | done | refused | error
    plan: list[Task]
    plan_version: int
    current_task: str | None
    shortage: dict
    shortage_summary: str
    candidates: list[dict]
    conflicts: list[dict]
    allocation: dict
    allocation_params: dict
    substitution_impact: dict
    document: dict
    drafts: dict
    outbox: list[dict]
    approved_messages: list[str]
    verification: dict
    sources_used: Annotated[dict, merge_dict]
    runtime_evidence: Annotated[dict, merge_dict]
    pending_changes: list[dict]
    feedback: Annotated[list[dict], operator.add]
    gate: dict | None
    events: Annotated[list[dict], operator.add]
    faults: list[str]
    replans: int
    final_summary: str
    understanding: str
    no_alternative: bool
    metrics: Annotated[dict, merge_dict]
