"""Scripted pharmacist: drives a case through every gate using a scenario's answers."""
from __future__ import annotations

import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from app.graph.runner import CaseManager  # noqa: E402


def answer_for(gate: dict, scenario: dict) -> dict:
    kind = gate.get("gate")
    ans = scenario.get("answers", {})
    if kind == "clarify":
        given = ans.get("clarify", {})
        out = {}
        for q in gate.get("questions", []):
            a = given.get(q["field"])
            if a is None:
                a = next((v for k, v in given.items() if k in q["field"] or q["field"] in k), None)
            if a is None:
                a = (q.get("options") or ["Not known"])[0]
            out[q["field"]] = a
        return {"action": "answer", "answers": out}
    if kind == "confirm_spec":
        return {"action": "approve", "spec_edits": ans.get("spec_edits", {})}
    if kind == "shortlist":
        res = {str(i): "Follow the current product label; update the network policy." for i, _ in enumerate(gate.get("conflicts", []))}
        sl = ans.get("shortlist", "approve")
        return {"action": sl if isinstance(sl, str) else "approve", "decisions": ans.get("decisions", {}), "conflict_resolutions": res}
    if kind == "allocation":
        a = ans.get("allocation", "approve")
        return {"action": a, "params": ans.get("allocation_params", {})}
    if kind == "messages":
        return {"action": "approve"}
    return {"action": "approve"}


def run_scenario(mgr: CaseManager, scenario: dict, verbose: bool = True, max_gates: int = 14) -> dict:
    t0 = time.time()
    cid = mgr.start(scenario["request"], faults=scenario.get("faults"), wait=True)
    pending_changes = list(scenario.get("changes", []))
    gates_seen: list[str] = []
    for _ in range(max_gates):
        view = mgr.view(cid)
        gate = view.get("gate")
        if not gate:
            break
        kind = gate.get("gate")
        gates_seen.append(kind)
        change = next((c for c in pending_changes if c["at_gate"] == kind), None)
        if change:
            pending_changes.remove(change)
            if verbose:
                print(f"  [{kind}] injecting change: {change['text'][:80]}")
            mgr.change(cid, change["text"], wait=True)
            continue
        ans = answer_for(gate, scenario)
        if verbose:
            print(f"  [{kind}] -> {ans['action']}")
        mgr.resume(cid, ans, wait=True)
    view = mgr.view(cid)
    return {"case_id": cid, "view": view, "events": list(mgr.events.get(cid, [])), "gates": gates_seen, "seconds": round(time.time() - t0, 1)}
