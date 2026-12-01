"""Action tools: document generation and the notification outbox.

Messages are drafted freely but can only be released after the shortage lead
pharmacist approves them (KHN-PHA-014 s5.2). Release goes to the in-app outbox.
"""
from __future__ import annotations

import time
import uuid
from pathlib import Path

from app.tools.base import ApprovalRequired, ToolContext, ToolError, tool
from app.tools.docx_writer import DocxBuilder

OUTPUTS = Path(__file__).resolve().parents[1] / "data" / "outputs"


def build_protocol(state: dict) -> tuple[bytes, str]:
    spec = state.get("case_spec") or {}
    cands = [c for c in state.get("candidates", []) if c.get("status") in ("approved", "recommended", "proposed")]
    excluded = [c for c in state.get("candidates", []) if c.get("status") in ("vetoed", "rejected")]
    alloc = state.get("allocation") or {}
    conflicts = state.get("conflicts", [])
    sources = state.get("sources_used", {})
    drug = spec.get("drug", "medicine")
    d = DocxBuilder()
    md: list[str] = []

    title = f"Shortage substitution protocol: {drug}"
    d.title(title)
    md.append(f"# {title}")
    meta = (
        f"Khor Health Network (fictional). Case {state.get('case_id', '')}. Prepared {time.strftime('%Y-%m-%d')} by the "
        "Shortfall decision-support system for review by the shortage lead pharmacist. Not valid until approved."
    )
    d.para(meta, "Small")
    md.append(f"_{meta}_")

    d.heading("1. Shortage")
    md.append("## 1. Shortage")
    lines = [
        f"Medicine: **{drug}** {spec.get('strength') or ''} {spec.get('form') or ''} ({spec.get('route') or 'route not stated'})",
        f"Affected sites: {', '.join(spec.get('sites') or ['all'])}",
        f"Patient groups: {', '.join(spec.get('patient_groups') or ['not specified'])}",
        f"Expected duration: {spec.get('expected_duration_days') or 'unknown'} days",
    ]
    if state.get("shortage_summary"):
        lines.append(state["shortage_summary"])
    if alloc:
        lines.append(f"Network days on hand: {alloc.get('network_days_on_hand')} ({alloc.get('tier')})")
    d.bullets(lines)
    md += [f"- {l}" for l in lines]

    d.heading("2. Approved alternatives")
    md.append("## 2. Approved alternatives")
    if cands:
        rows = [[c["drug"], c.get("applies_to", ""), c.get("dosing_note", ""), c.get("cautions", ""), " ".join(f"[{s}]" for s in c.get("citations", []))] for c in cands]
        d.table(["Alternative", "Applies to", "Dose equivalence (from source)", "Cautions / exclusions", "Sources"], rows, [1500, 1600, 2400, 2300, 1200])
        md.append("| Alternative | Applies to | Dose equivalence | Cautions | Sources |\n|---|---|---|---|---|")
        md += [f"| {' | '.join(str(x) for x in r)} |" for r in rows]
    else:
        d.para("No alternative has been approved.")
        md.append("No alternative has been approved.")

    if excluded:
        d.heading("3. Alternatives considered and excluded")
        md.append("## 3. Alternatives considered and excluded")
        items = [f"**{c['drug']}**: {c.get('veto_reason') or c.get('reason', '')} {' '.join(f'[{s}]' for s in c.get('citations', []))}" for c in excluded]
        d.bullets(items)
        md += [f"- {i}" for i in items]

    if conflicts:
        d.heading("4. Source conflicts and decisions")
        md.append("## 4. Source conflicts and decisions")
        items = [f"{c.get('summary')} Decision: {c.get('resolution') or 'pending pharmacist decision'}" for c in conflicts]
        d.bullets(items)
        md += [f"- {i}" for i in items]

    if alloc:
        d.heading("5. Allocation plan")
        md.append("## 5. Allocation plan")
        p = f"Product {alloc.get('product')}, horizon {alloc.get('horizon_days')} days. Coverage by priority: " + ", ".join(
            f"{k} {round(v * 100)}%" for k, v in (alloc.get("coverage_by_priority") or {}).items()
        )
        d.para(p)
        md.append(p)
        rows = [[a["site_id"], a["ward"], a["priority"], a["daily_demand"], a["allocated"], a["days_covered"], a["unmet"]] for a in alloc.get("allocations", [])]
        d.table(["Site", "Ward", "Priority", "Daily use", "Allocated", "Days covered", "Unmet"], rows, [800, 2700, 900, 1100, 1100, 1200, 1000])
        md.append("| Site | Ward | Priority | Daily use | Allocated | Days covered | Unmet |\n|---|---|---|---|---|---|---|")
        md += [f"| {' | '.join(str(x) for x in r)} |" for r in rows]
        if alloc.get("transfers"):
            items = [f"{t['units']} units from {t['from']} to {t['to']} (lead time {t['lead_time_hours']} h{', cold chain' if t['cold_chain'] else ''})" for t in alloc["transfers"]]
            d.para("Transfers:")
            d.bullets(items)
            md.append("Transfers:")
            md += [f"- {i}" for i in items]
        for e in alloc.get("escalations", []):
            d.para(f"**Escalation:** {e}")
            md.append(f"**Escalation:** {e}")

    if sources:
        d.heading("Sources")
        md.append("## Sources")
        items = [f"[{cid}] {meta.get('title', '')} {meta.get('url', '')}" for cid, meta in sources.items()]
        d.bullets(items)
        md += [f"- {i}" for i in items]

    note = "Decision support only. Prescribers remain responsible for individual patient decisions (KHN-PHA-014 s3.3)."
    d.para(note, "Small")
    md.append(f"_{note}_")
    return d.to_bytes(), "\n".join(md)


@tool(
    "generate_protocol_document",
    "Generate the substitution protocol and allocation plan as a Word document from the current verified case state. "
    "Call after candidates have been reviewed and the allocation plan exists.",
    {"type": "object", "properties": {}, "required": []},
)
def generate_protocol_document(ctx: ToolContext) -> dict:
    data, md = build_protocol(ctx.case_state)
    folder = OUTPUTS / ctx.case_id
    folder.mkdir(parents=True, exist_ok=True)
    name = f"protocol_{(ctx.case_state.get('case_spec') or {}).get('drug', 'case').replace(' ', '_')}.docx"
    (folder / name).write_bytes(data)
    (folder / name.replace(".docx", ".md")).write_text(md, encoding="utf-8")
    return {"file": name, "path": f"/api/cases/{ctx.case_id}/files/{name}", "bytes": len(data), "preview_markdown": md[:2500]}


@tool(
    "draft_message",
    "Draft a notification for prescribers, ward nurses in charge, or procurement. Drafts wait for pharmacist approval "
    "and are not sent.",
    {
        "type": "object",
        "properties": {
            "audience": {"type": "string", "enum": ["prescribers", "ward_nurses", "procurement", "medical_director"]},
            "recipients": {"type": "array", "items": {"type": "string"}, "description": "e.g. specialties or ward ids"},
            "subject": {"type": "string"},
            "body": {"type": "string", "description": "Plain text. State tier, effective date, what changes, where the protocol is."},
        },
        "required": ["audience", "subject", "body"],
    },
)
def draft_message(ctx: ToolContext, audience: str, subject: str, body: str, recipients: list[str] | None = None) -> dict:
    mid = f"msg-{uuid.uuid4().hex[:6]}"
    ctx.drafts[mid] = {"id": mid, "audience": audience, "recipients": recipients or [], "subject": subject, "body": body,
                       "status": "pending_approval", "created": time.time()}
    return {"message_id": mid, "status": "pending_approval"}


@tool(
    "send_message",
    "Release an approved message to the outbox. Fails unless the pharmacist has approved this message id.",
    {"type": "object", "properties": {"message_id": {"type": "string"}}, "required": ["message_id"]},
)
def send_message(ctx: ToolContext, message_id: str) -> dict:
    msg = ctx.drafts.get(message_id)
    if msg is None:
        raise ToolError(f"no draft {message_id}")
    if message_id not in ctx.approved_messages:
        raise ApprovalRequired(f"{message_id} has not been approved by the shortage lead pharmacist (KHN-PHA-014 s5.2)")
    msg = {**msg, "status": "sent", "sent_at": time.time()}
    ctx.drafts[message_id] = msg
    ctx.outbox.append(msg)
    return {"message_id": message_id, "status": "sent", "channel": "in-app outbox"}
