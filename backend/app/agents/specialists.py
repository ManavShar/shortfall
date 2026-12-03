"""The specialist agents. Each takes the shared case state and returns a state update."""
from __future__ import annotations

import json
from typing import Literal

from pydantic import BaseModel, Field

from app.agents.runtime import AgentRun, lookup_chunk
from app.graph.state import CaseSpec, event
from app.rag import grounding
from app.tools import ToolContext
from app.tools.internal import resolve_products


def _j(obj) -> str:
    return json.dumps(obj, ensure_ascii=False, default=str)


# --------------------------------------------------------------------- Intake
class Question(BaseModel):
    field: str
    question: str
    options: list[str] = Field(default_factory=list)


class IntakeOut(BaseModel):
    spec: CaseSpec
    missing_or_ambiguous: list[str] = Field(default_factory=list, description="Fields that block planning")
    questions: list[Question] = Field(default_factory=list, description="At most 3 targeted follow-up questions")
    understanding: str = Field("", description="One or two sentences restating the objective")


INTAKE_SYS = """Role: Intake agent. Turn the pharmacist's message (plus any answers already given) into a structured case.
1. Decide if the request is in scope: a pharmacist or clinician managing a medicine shortage, substitution or stock
   allocation in the network. A patient or member of the public asking how much of a medicine they should take is NOT in
   scope; set in_scope=false and explain in scope_reason.
2. Use inventory_query (query_type 'products') to see which presentations of the drug the network stocks, and fill
   product_ids when the message makes the presentation clear.
3. Ask a follow-up question ONLY when one of these is missing and planning cannot start without it:
   - field 'drug': the medicine is not named;
   - field 'presentation': several presentations are stocked and the message does not say which one is short;
   - field 'patient_groups': it is unclear which patients use the short product;
   - field 'allergies_or_exclusions': the message hints at an allergy or exclusion without saying what it is.
   Do not ask about delivery dates, shortage length, alternatives, allocation or anything the other agents will work out.
   Never repeat a question that has already been answered. If nothing is missing, return no questions.
4. Fill fields from the message and answers; leave unknown fields empty. Never invent facts the user did not give.
5. Put every other medicine the message says is short in additional_shortages."""


def run_intake(state: dict, ctx: ToolContext, emit) -> tuple[dict, AgentRun]:
    run = AgentRun("intake", ctx, emit)
    answers = "\n".join(f"Q: {c.get('question')}\nA: {c.get('answer')}" for c in state.get("clarifications", []))
    prior = state.get("case_spec") or {}
    user = f"Pharmacist message:\n{state['request']}\n"
    if answers:
        user += f"\nAnswers already given:\n{answers}\n"
    if prior:
        user += f"\nCase spec so far (update it, keep confirmed values):\n{_j(prior)}\n"
    for ch in state.get("pending_changes") or []:
        user += f"\nNew information from the pharmacist: {ch.get('text')}\n"
    out = run.run(INTAKE_SYS, user, ["inventory_query", "rxnorm_lookup"], IntakeOut, max_steps=5)

    spec = out.spec.model_dump()
    # Deterministic guard: resolve products and require a presentation when several are stocked.
    if spec.get("drug") and not spec.get("product_ids"):
        prods = resolve_products(spec["drug"])
        forms = {p["form"] for p in prods}
        if len(prods) == 1:
            spec["product_ids"] = [prods[0]["product_id"]]
        elif prods and spec.get("form"):
            match = [p["product_id"] for p in prods if (spec["form"] or "").lower() in (p["name"] + " " + p["form"]).lower()]
            if match:
                spec["product_ids"] = match
        if not spec["product_ids"] and len(forms) > 1 and not any(q.field in ("form", "presentation", "product_ids") for q in out.questions):
            out.questions.append(Question(field="presentation", question=f"Which {spec['drug']} presentation is short?",
                                          options=[f"{p['name']} {p['strength']}" for p in prods]))
    if spec.get("in_scope") and not spec.get("drug"):
        out.questions = out.questions or [Question(field="drug", question="Which medicine is in shortage?")]
    # Deterministic filter: only plan-critical fields that are still empty, never asked twice, one round
    # (a second round only if the drug or presentation is still unknown).
    prior = state.get("clarifications", [])
    asked = {c.get("field") for c in prior}
    asked_q = {c.get("question", "").strip().lower() for c in prior}
    no_product = not spec.get("product_ids")
    allowed = {"drug": not spec.get("drug"), "presentation": no_product, "form": no_product, "product_ids": no_product,
               "strength": no_product, "patient_groups": not spec.get("patient_groups"),
               "allergies_or_exclusions": not spec.get("allergies_or_exclusions")}
    rounds = len({c.get("round", 1) for c in prior}) if prior else 0
    keep = []
    for q in out.questions:
        f = q.field.strip().lower()
        if not allowed.get(f) or f in asked or q.question.strip().lower() in asked_q:
            continue
        if rounds >= 2 or (rounds >= 1 and f not in ("drug", "presentation", "form", "product_ids", "strength")):
            continue
        keep.append(q)
    return {"spec": spec, "questions": [q.model_dump() for q in keep[:3]], "understanding": out.understanding}, run


# --------------------------------------------------------------- Shortage intel
class ShortageOut(BaseModel):
    fda_status: str = Field(description="Status in the FDA shortage database, or 'not listed'")
    summary: str = Field(description="2-4 sentences with [citations]: status, affected presentations, reason/expected recovery if given, network stock position")
    affected_product_ids: list[str] = Field(default_factory=list)
    network_days_on_hand: float | None = None
    tier: str = Field("", description="Network shortage tier per KHN-PHA-014 s2")
    citations: list[str] = Field(default_factory=list)


SHORTAGE_SYS = """Role: Shortage intelligence agent. Establish the facts of the shortage.
- Check the FDA drug shortages database with fda_shortage_status.
- Check network stock for the affected product(s) with inventory_query (query_type 'stock'): on hand per site, daily
  use, days on hand, pending orders and whether they are confirmed.
- Find the shortage tier thresholds in policy KHN-PHA-014 with knowledge_search and state the tier that applies.
Cite FDA shortage records with the citation_ids the tool returns and policy with passage ids."""


def run_shortage_intel(state: dict, ctx: ToolContext, emit) -> tuple[dict, AgentRun]:
    run = AgentRun("shortage_intel", ctx, emit)
    spec = state["case_spec"]
    user = f"Case:\n{_j(spec)}"
    out = run.run(SHORTAGE_SYS, user, ["fda_shortage_status", "inventory_query", "knowledge_search", "clinical_calculator"], ShortageOut, max_steps=6)
    return {"shortage": out.model_dump(), "shortage_summary": out.summary}, run


# --------------------------------------------------------------- Clinical evidence
class Candidate(BaseModel):
    drug: str
    rationale: str = Field(description="Why it can replace the short medicine, with [citations]")
    applies_to: str = Field("", description="Which patient groups / indications it is proposed for")
    dosing_note: str = Field("", description="Dose or equivalence for this use, copied from a cited label or policy passage, with [citation]; empty if not found")
    cautions: str = Field("", description="Key cautions, with [citations]")
    citations: list[str] = Field(default_factory=list)
    product_id: str | None = Field(None, description="Network inventory product id if stocked")


class Conflict(BaseModel):
    summary: str = Field(description="What disagrees, e.g. policy threshold vs label threshold")
    citations: list[str] = Field(default_factory=list)


class EvidenceOut(BaseModel):
    candidates: list[Candidate] = Field(description="2-4 alternatives, best first")
    conflicts: list[Conflict] = Field(default_factory=list)
    notes: str = ""


EVIDENCE_SYS = """Role: Clinical evidence agent. Propose therapeutic alternatives for the medicine in shortage.
Work like a pharmacist:
1. Check the network interchange list (knowledge_search, sources ['policy']) for pre-approved alternatives.
2. Use rxnorm_lookup and rxclass_members to see pharmacologically related drugs.
3. For each candidate you keep, read its FDA label (openfda_label) for indications and dosage, and copy dose or
   equivalence wording exactly with the passage id. For antibiotics the WHO AWaRe book is also a valid source.
4. Check network stock of the candidates (inventory_query, query_type 'formulary_alternatives_stock').
5. Report any disagreement between the network policy and the label as a conflict.
Respect constraints in the case (allergies, populations, exclusions, rejected or vetoed drugs). Do not re-propose a drug
that has been vetoed or rejected."""


def run_evidence(state: dict, ctx: ToolContext, emit) -> tuple[dict, AgentRun]:
    run = AgentRun("evidence", ctx, emit)
    spec = state["case_spec"]
    excluded = [c for c in state.get("candidates", []) if c.get("status") in ("vetoed", "rejected")]
    user = f"Case:\n{_j(spec)}\n\nShortage facts:\n{state.get('shortage_summary', '')}\n"
    if excluded:
        user += "\nAlready excluded (do not propose again):\n" + "\n".join(f"- {c['drug']}: {c.get('veto_reason') or c.get('reason', '')}" for c in excluded)
    fb = [f for f in state.get("feedback", []) if f.get("gate") in ("shortlist", "change")]
    if fb:
        user += "\nPharmacist feedback to respect:\n" + "\n".join(f"- {f.get('text')}" for f in fb if f.get("text"))
    out = run.run(EVIDENCE_SYS, user, ["knowledge_search", "rxnorm_lookup", "rxclass_members", "openfda_label", "inventory_query"], EvidenceOut, max_steps=9)
    import re as _re

    def key(name: str) -> str:
        return _re.sub(r"\s+", " ", _re.sub(r"\(.*?\)|[^a-z ]", " ", name.lower())).strip()

    keep = [c for c in state.get("candidates", []) if c.get("status") in ("vetoed", "rejected", "approved", "recommended")]
    seen = {key(c["drug"]) for c in keep}
    short_ids = set(spec.get("product_ids") or [])
    short_names = {key(spec.get("drug") or ""), key(f"{spec.get('drug')} {spec.get('form') or ''}")}
    new = []
    for c in out.candidates:
        k = key(c.drug)
        if k in seen or (c.product_id and c.product_id in short_ids) or k in short_names:
            run.log(event("note", "evidence", f"Dropped '{c.drug}': it is the product in shortage or a duplicate."))
            continue
        seen.add(k)
        d = c.model_dump()
        d["status"] = "proposed"
        new.append(d)
    conflicts = state.get("conflicts", []) + [c.model_dump() | {"raised_by": "evidence"} for c in out.conflicts]
    return {"candidates": keep + new, "conflicts": conflicts}, run


# --------------------------------------------------------------- Safety
class Verdict(BaseModel):
    drug: str
    verdict: Literal["safe", "caution", "veto"]
    reasons: str = Field(description="Specific reasons with [citations]")
    citations: list[str] = Field(default_factory=list)
    conditions: str = Field("", description="Conditions under which it may be used (e.g. exclude severe renal impairment)")


class SafetyOut(BaseModel):
    verdicts: list[Verdict]


SAFETY_SYS = """Role: Safety agent. Independently check each proposed alternative against the case constraints.
For every candidate, read the label contraindications, warnings and use in specific populations (openfda_label) and
search policy where relevant. Check: allergy and cross-sensitivity (e.g. penicillin allergy vs cephalosporins), the
affected patient groups (paediatric, renal impairment, pregnancy, oncology regimen), interactions, and whether the dose
form suits the population. Use clinical_calculator only with patient values the pharmacist actually gave; never invent
ages, weights or lab values. With no patient values, state the population-level rule from the label instead.
- verdict 'veto' when the candidate is unsafe or unsupported for the affected population, with the reason. A
  contraindication that applies only to patients with a particular history (e.g. hypersensitivity to the drug) is a
  'caution' with that condition, UNLESS the case says the affected patients have that history; then it is a 'veto'.
  Cross-reactivity counts: an immediate-type (anaphylactic) penicillin allergy rules out every penicillin, including
  amoxicillin and amoxicillin-clavulanate, and policy may also exclude cephalosporins.
- verdict 'caution' when usable only with conditions; state them.
- verdict 'safe' only when the evidence supports it for this population.
You do not have to agree with the evidence agent."""


def run_safety(state: dict, ctx: ToolContext, emit) -> tuple[dict, AgentRun]:
    run = AgentRun("safety", ctx, emit)
    spec = state["case_spec"]
    pending = [c for c in state.get("candidates", []) if c.get("status") == "proposed"]
    user = f"Case constraints:\n{_j(spec)}\n\nCandidates to check:\n" + "\n".join(
        f"- {c['drug']} (for: {c.get('applies_to', '')}); evidence agent said: {c.get('rationale', '')[:400]}" for c in pending
    )
    out = run.run(SAFETY_SYS, user, ["openfda_label", "knowledge_search", "clinical_calculator"], SafetyOut, max_steps=9)
    by = {v.drug.lower(): v for v in out.verdicts}
    cands, vetoes = [], []
    for c in state.get("candidates", []):
        c = dict(c)
        if c.get("status") == "proposed":
            v = by.get(c["drug"].lower()) or next((x for k, x in by.items() if k in c["drug"].lower() or c["drug"].lower() in k), None)
            if v is None:  # names differ in wording: match on shared drug-name words
                import re as _re

                words = {w for w in _re.findall(r"[a-z]{5,}", c["drug"].lower())} - {"suspension", "tablets", "capsules", "injection", "chewable", "potassium", "sodium", "hydrochloride"}
                v = next((x for k, x in by.items() if words & set(_re.findall(r"[a-z]{5,}", k))), None)
            if v is None:
                c["status"], c["safety"] = "proposed", {"verdict": "unchecked", "reasons": "Safety agent did not return a verdict."}
            elif v.verdict == "veto":
                c["status"], c["veto_reason"] = "vetoed", v.reasons
                c["citations"] = sorted(set(c.get("citations", []) + v.citations))
                vetoes.append(c["drug"])
            else:
                c["status"] = "recommended"
                c["safety"] = v.model_dump()
                if v.conditions:
                    c["cautions"] = (c.get("cautions", "") + " " + v.conditions).strip()
                c["citations"] = sorted(set(c.get("citations", []) + v.citations))
        cands.append(c)
    return {"candidates": cands, "vetoes": vetoes}, run


# --------------------------------------------------------------- Supply
class SupplyOut(BaseModel):
    product_id: str
    horizon_days: float | None = None
    demand_overrides: dict[str, float] = Field(default_factory=dict)
    excluded_wards: list[str] = Field(default_factory=list)
    summary: str = Field(description="3-5 sentences: coverage by priority, transfers, unmet demand, what the substitution changes; cite policy [ids]")
    citations: list[str] = Field(default_factory=list)


SUPPLY_SYS = """Role: Supply and allocation agent. Make the remaining stock go as far as possible under policy KHN-PHA-022.
1. Read stock and ward usage for the short product (inventory_query 'stock').
2. Run allocation_optimizer first with current demand (no overrides) to see the real position.
3. Then consider conservation: P3 uses that policy KHN-PHA-022 restricts at Tier 2+ can be excluded (excluded_wards), and
   demand can move to an approved alternative ONLY for the wards and patient groups that alternative applies to, and only
   if the alternative has stock (inventory_query). Never reduce a P1 ward's demand by more than half on your own: if that
   seems necessary, keep the demand and say in the summary that the pharmacist should decide. Never set demand to zero
   for a curative-intent or intensive-care ward.
4. Run allocation_optimizer again with those changes. The last run is the plan you propose. Apply pharmacist adjustments exactly.
5. Summarise coverage, transfers, unmet demand and every assumption you made, citing policy [ids]."""


def run_supply(state: dict, ctx: ToolContext, emit) -> tuple[dict, AgentRun]:
    run = AgentRun("supply", ctx, emit)
    spec = state["case_spec"]
    approved = [c for c in state.get("candidates", []) if c.get("status") in ("approved", "recommended")]
    user = (
        f"Case:\n{_j(spec)}\n\nShortage facts:\n{state.get('shortage_summary', '')}\n\nApproved alternatives:\n"
        + ("\n".join(f"- {c['drug']} for {c.get('applies_to', '')} (product {c.get('product_id')})" for c in approved) or "- none")
    )
    params = state.get("allocation_params") or {}
    if params:
        user += f"\n\nPharmacist adjustments to apply exactly: {_j(params)}"
    fb = [f for f in state.get("feedback", []) if f.get("gate") in ("allocation", "change")]
    if fb:
        user += "\nPharmacist feedback:\n" + "\n".join(f"- {f.get('text')}" for f in fb if f.get("text"))
    out = run.run(SUPPLY_SYS, user, ["inventory_query", "allocation_optimizer", "clinical_calculator", "knowledge_search"], SupplyOut, max_steps=7)
    results = [e["result"] for e in run.events if e["kind"] == "tool_result" and e.get("tool") == "allocation_optimizer" and e.get("ok")]
    if not results:  # the model never ran the optimiser: run it deterministically so the plan exists
        from app.tools.allocation import plan_allocation

        pid = out.product_id or (spec.get("product_ids") or [None])[0]
        if not pid:
            raise RuntimeError("supply agent could not identify the product to allocate")
        kwargs = {k: v for k, v in {**params, "demand_overrides": out.demand_overrides or params.get("demand_overrides"),
                                     "excluded_wards": out.excluded_wards or params.get("excluded_wards")}.items() if v}
        res = plan_allocation(pid, **kwargs)
        run.log(event("note", "supply", "Optimiser run deterministically with the agent's parameters."))
        results = [res]
    alloc = results[-1]
    # Guard: refuse plans that silently cut a P1 ward's demand by more than half unless the pharmacist asked for it.
    from app.tools.allocation import plan_allocation
    from app.tools.internal import stock_snapshot

    base_daily = {u["ward_id"]: (u["avg_daily"], u["priority"]) for u in stock_snapshot(alloc["product_id"])["usage_by_ward"]}
    asked_over = params.get("demand_overrides") or {}
    asked_excl = params.get("excluded_wards") or []
    od = dict(alloc["assumptions"].get("demand_overrides") or {})
    reverted = [w for w, v in od.items() if base_daily.get(w, (0, ""))[1] == "P1" and v < 0.5 * base_daily[w][0] and w not in asked_over]
    for w in reverted:
        od.pop(w)
    excl_all = alloc["assumptions"].get("excluded_wards", [])
    excl = [w for w in excl_all if not (base_daily.get(w, (0, ""))[1] == "P1" and w not in asked_excl)]
    reverted += [w for w in excl_all if w not in excl]
    if reverted:
        kw = {k: v for k, v in {"horizon_days": alloc["horizon_days"], "demand_overrides": od, "excluded_wards": excl,
                                "priority_overrides": alloc["assumptions"].get("priority_overrides")}.items() if v}
        alloc = plan_allocation(alloc["product_id"], **kw)
        run.log(event("decision", "supply", f"Guard: kept full P1 demand for {', '.join(reverted)}; cutting P1 use is left to the pharmacist."))
        out.summary += " P1 demand was kept at current levels; any reduction for P1 wards needs a pharmacist decision."
    baseline = plan_allocation(alloc["product_id"], horizon_days=alloc["horizon_days"])
    alloc["baseline"] = {k: baseline[k] for k in ("coverage_by_priority", "unmet_by_priority", "transfers")}
    alloc["summary"] = out.summary
    alloc["citations"] = out.citations
    alloc["runs"] = len(results)
    return {"allocation": alloc}, run


# --------------------------------------------------------------- Comms
class CommsOut(BaseModel):
    summary: str
    message_ids: list[str] = Field(default_factory=list)


COMMS_SYS = """Role: Communications agent. Produce the deliverables for the approved plan.
1. Call generate_protocol_document once to build the Word protocol from the verified case state.
2. Draft one message per audience with draft_message: prescribers in the affected specialties, ward nurses in charge
   of affected wards, and procurement. Each must state the tier, the effective date (today), what changes for that
   reader, and that the full protocol is attached in Shortfall. Keep each under 120 words. Use only facts from the case
   state below, with the same [citations] where a clinical fact is stated.
3. Try send_message for one draft: it must be refused until the pharmacist approves. Report that drafts are waiting."""


def run_comms(state: dict, ctx: ToolContext, emit) -> tuple[dict, AgentRun]:
    run = AgentRun("comms", ctx, emit)
    approved = [c for c in state.get("candidates", []) if c.get("status") in ("approved", "recommended")]
    alloc = state.get("allocation") or {}
    brief = {
        "case_spec": state.get("case_spec"),
        "shortage": state.get("shortage_summary"),
        "tier": alloc.get("tier"),
        "approved_alternatives": [{k: c.get(k) for k in ("drug", "applies_to", "dosing_note", "cautions", "citations")} for c in approved],
        "allocation": {k: alloc.get(k) for k in ("product", "coverage_by_priority", "unmet_by_priority", "transfers", "escalations", "summary")},
    }
    out = run.run(COMMS_SYS, f"Case state:\n{_j(brief)}", ["generate_protocol_document", "draft_message", "send_message"], CommsOut, max_steps=8)
    docs = [e["result"] for e in run.events if e["kind"] == "tool_result" and e.get("tool") == "generate_protocol_document" and e.get("ok")]
    if not docs:
        from app.tools.actions import generate_protocol_document

        docs = [generate_protocol_document(ctx)]
        run.log(event("note", "comms", "Protocol document generated deterministically."))
    return {"document": docs[-1], "drafts": dict(ctx.drafts)}, run


# --------------------------------------------------------------- Verifier
class ClaimJudgement(BaseModel):
    index: int
    supported: Literal["yes", "partly", "no"]
    note: str = ""


class JudgeOut(BaseModel):
    judgements: list[ClaimJudgement]


JUDGE_SYS = """Role: Verifier. For each numbered claim, decide whether the quoted source passages support it.
'yes' = fully supported, 'partly' = some detail not in the passages, 'no' = not supported or contradicted.
Judge only against the passages and the case data shown. Be strict about numbers and populations."""


def verify_texts(texts: dict[str, tuple[str, list[str]]], ctx: ToolContext, emit, use_llm: bool = True, context_text: str = "",
                 case_facts: str = "") -> tuple[dict, AgentRun]:
    """Deterministic grounding check on every text, then an LLM support check on cited claims.

    texts maps a key to (text, field-level citation ids used when a sentence has no inline citation)."""
    run = AgentRun("verifier", ctx, emit)
    look = lookup_chunk(ctx)
    report = {"items": {}, "totals": {"claims": 0, "flagged": 0, "llm_checked": 0, "llm_unsupported": 0, "attributed": 0}}
    claims_for_llm = []
    for key, (text, fallback) in texts.items():
        if not text:
            continue
        checks = grounding.check_text(text, look, fallback, context_text)
        report["totals"]["attributed"] += sum(1 for c in checks if c.attributed)
        summ = grounding.summarise(checks)
        report["items"][key] = summ
        report["totals"]["claims"] += summ["claim_sentences"]
        report["totals"]["flagged"] += summ["flagged"]
        for c in checks:
            if c.citations and not c.unknown_citations:
                claims_for_llm.append((key, c))
    if use_llm and claims_for_llm:
        claims_for_llm = claims_for_llm[:16]
        blocks = []
        for i, (_, c) in enumerate(claims_for_llm):
            passages = "\n".join(f"  [{cid}] {(look(cid) or {}).get('text', '')[:700]}" for cid in c.citations[:3])
            blocks.append(f"Claim {i}: {grounding.CITE.sub('', c.sentence).strip()}\nPassages:\n{passages}")
        if case_facts:
            blocks.insert(0, "Case data from the system's own tools (inventory, shortage tier, allocation optimiser); claims about "
                             f"these figures may be supported by it:\n{case_facts[:1800]}")
        try:
            out = run.ask_json(JUDGE_SYS, "\n\n".join(blocks), JudgeOut)
            for j in out.judgements:
                if 0 <= j.index < len(claims_for_llm):
                    key, c = claims_for_llm[j.index]
                    report["totals"]["llm_checked"] += 1
                    if j.supported == "no":
                        report["totals"]["llm_unsupported"] += 1
                        report["items"][key].setdefault("llm_issues", []).append({"sentence": c.sentence, "verdict": j.supported, "note": j.note})
        except Exception as exc:  # the deterministic layer still stands
            run.log(event("note", "verifier", f"LLM support check skipped: {exc}"))
    t = report["totals"]
    t["unsupported_rate"] = round((t["flagged"] + t["llm_unsupported"]) / t["claims"], 3) if t["claims"] else 0.0
    run.log(event("verification", "verifier", f"{t['claims']} cited claims checked, {t['flagged']} failed the source check, "
                  f"{t['llm_unsupported']} judged unsupported.", report=t))
    return report, run
