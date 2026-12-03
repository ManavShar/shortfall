"""Unit tests for the deterministic parts: planner, grounding checker, allocator, calculators, tools."""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

import pytest  # noqa: E402

from app.graph import planner as P  # noqa: E402
from app.rag import grounding  # noqa: E402
from app.tools import ToolContext, run_tool  # noqa: E402
from app.tools.allocation import plan_allocation  # noqa: E402
from app.tools.docx_writer import DocxBuilder  # noqa: E402


# ------------------------------------------------------------------ planner
def test_default_plan_is_dag_and_starts_with_intake():
    plan = P.default_plan()
    assert P.is_dag(plan)
    assert [t["id"] for t in P.ready_tasks(plan)] == ["intake"]


def test_invalidation_keeps_upstream_work():
    plan = P.default_plan()
    for t in plan[:9]:  # everything up to the allocation gate is done
        t["status"] = "done"
    plan2, changed = P.invalidate_from(plan, "supply", "census rose")
    status = {t["id"]: t["status"] for t in plan2}
    assert status["evidence"] == "done" and status["safety"] == "done"
    assert status["supply"] == "pending" and status["allocation"] == "pending"
    assert set(changed) == {"supply", "allocation"}


def test_invalidate_candidates_resets_downstream_only():
    plan = P.default_plan()
    for t in plan[:7]:
        t["status"] = "done"
    plan2, changed = P.invalidate_from(plan, "evidence", "new allergy")
    status = {t["id"]: t["status"] for t in plan2}
    assert status["shortage_intel"] == "done"
    assert {"evidence", "safety", "verify_evidence", "shortlist"} <= set(changed)


def test_insert_round_rewires_shortlist():
    plan = P.default_plan()
    for t in plan[:6]:
        t["status"] = "done"
    plan2, added = P.insert_round(plan, "all vetoed")
    assert P.is_dag(plan2)
    assert P.get_task(plan2, "shortlist")["depends_on"] == [added[-1]]
    assert [t["id"] for t in P.ready_tasks(plan2)] == [added[0]]


def test_plan_from_selection_keeps_mandatory_steps():
    plan = P.plan_from_selection(["intake", "evidence"])
    ids = [t["id"] for t in plan]
    for must in ["confirm_spec", "supply", "messages", "dispatch"]:
        assert must in ids
    assert P.is_dag(plan)


# ------------------------------------------------------------------ grounding
CHUNKS = {
    "fda:x:dosage": {"text": "The recommended dose is 40 mg once daily by subcutaneous injection. Reduce to 30 mg once daily when creatinine clearance is below 30 mL/min."},
}


def look(cid):
    return CHUNKS.get(cid)


def test_grounding_accepts_cited_numbers():
    r = grounding.check_text("Give 40 mg once daily [fda:x:dosage].", look)
    assert all(c.ok for c in r)


def test_grounding_flags_number_not_in_source():
    r = grounding.check_text("Give 60 mg once daily [fda:x:dosage].", look)
    assert r[0].unsupported_numbers == ["60 mg"]


def test_grounding_flags_uncited_dose_and_unknown_id():
    r = grounding.check_text("Give 40 mg once daily. Reduce in renal impairment [fda:y:dosage].", look)
    assert r[0].needs_citation
    assert r[1].unknown_citations == ["fda:y:dosage"]


def test_threshold_numbers_checked():
    r = grounding.check_text("Reduce the dose when creatinine clearance is below 20 mL/min [fda:x:dosage].", look)
    assert r[0].unsupported_numbers


# ------------------------------------------------------------------ allocator
def test_allocation_respects_priority_and_reports_unmet():
    r = plan_allocation("cisplatin-50")
    cov = r["coverage_by_priority"]
    assert cov["P1"] < 1.0 and cov.get("P2", 0) == 0.0
    assert r["unmet_by_priority"]["P1"] > 0
    assert any("Medical Director" in e for e in r["escalations"])
    assert r["transfers"] and r["transfers"][0]["to"] == "KOC"


def test_allocation_never_exceeds_supply():
    r = plan_allocation("amox-susp-250")
    assert r["supply_used"] <= r["supply_available"] + 1e-6


def test_reducing_demand_improves_coverage():
    base = plan_allocation("cisplatin-50")
    less = plan_allocation("cisplatin-50", demand_overrides={"KOC-CUR": 5.0}, excluded_wards=["KGH-4A"])
    assert less["coverage_by_priority"]["P1"] >= base["coverage_by_priority"]["P1"]


def test_retention_buffer_limits_transfers():
    r = plan_allocation("heparin-5000", retention_buffer_days=2)
    for t in r["transfers"]:
        assert t["units"] > 0


# ------------------------------------------------------------------ tools
def test_calculator_operations():
    ctx = ToolContext(case_id="t")
    r = run_tool("clinical_calculator", {"operation": "calvert", "target_auc": 5, "gfr": 140}, ctx)
    assert r["ok"] and r["result"]["value"] == 750 and r["result"]["gfr_used"] == 125
    r = run_tool("clinical_calculator", {"operation": "crcl", "age": 70, "weight_kg": 60, "serum_creatinine_mg_dl": 1.2, "sex": "female"}, ctx)
    assert r["ok"] and abs(r["result"]["value"] - 41.3) < 0.1
    r = run_tool("clinical_calculator", {"operation": "expression", "expression": "__import__('os')"}, ctx)
    assert not r["ok"]


def test_send_requires_approval():
    ctx = ToolContext(case_id="t")
    d = run_tool("draft_message", {"audience": "procurement", "subject": "s", "body": "b"}, ctx)
    mid = d["result"]["message_id"]
    r = run_tool("send_message", {"message_id": mid}, ctx)
    assert not r["ok"] and r["approval_required"]
    ctx.approved_messages.add(mid)
    r = run_tool("send_message", {"message_id": mid}, ctx)
    assert r["ok"] and len(ctx.outbox) == 1


def test_fault_injection_falls_back_to_cache():
    ctx = ToolContext(case_id="t", faults={"openfda"})
    r = run_tool("fda_shortage_status", {"drug": "cisplatin"}, ctx)
    assert r["ok"] and "cache" in r["result"]["retrieved_via"]


def test_inventory_is_read_only_and_resolves():
    ctx = ToolContext(case_id="t")
    r = run_tool("inventory_query", {"query_type": "products", "drug": "amoxicillin"}, ctx)
    assert r["ok"] and len(r["result"]["products"]) >= 2


def test_docx_writer_produces_zip():
    d = DocxBuilder()
    d.title("T")
    d.table(["a", "b"], [[1, 2]])
    data = d.to_bytes()
    assert data[:2] == b"PK"


def test_field_level_citations_are_attributed():
    r = grounding.check_text("Reduce to 30 mg once daily in severe renal impairment.", look, fallback_citations=["fda:x:dosage"])
    assert r[0].attributed and r[0].ok


def test_trusted_context_numbers_accepted():
    r = grounding.check_text("Switch to the 250 mg/5 mL suspension [fda:x:dosage].", look, context_text="Amoxicillin for oral suspension 250 mg/5 mL")
    assert r[0].ok


def test_lookup_tolerates_subclause_and_missing_chunk_number():
    from app.agents.runtime import lookup_chunk

    f = lookup_chunk(ToolContext(case_id="t"))
    assert f("KHN-PHA-022:s5.2")["id"] == "KHN-PHA-022:s5"
    assert f("fda:carboplatin:dosage:99") is not None
    assert f("made:up:id") is None


def test_planner_never_drops_safety_or_source_check():
    plan = P.plan_from_selection(["intake", "evidence", "supply"])
    ids = [t["id"] for t in plan]
    assert {"safety", "verify_evidence", "shortlist"} <= set(ids)
    assert ids.index("evidence") < ids.index("safety") < ids.index("verify_evidence") < ids.index("shortlist")
