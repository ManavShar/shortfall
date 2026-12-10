# Evaluation results

## Per scenario (agentic system)

| Scenario | Status | Gates | Usable alternatives | Vetoed | Re-plans | Tool calls | Cited claims | Unsupported | Seconds |
|---|---|---|---|---|---|---|---|---|---|
| S1_cisplatin_clean | done | confirm_spec, shortlist, allocation, messages | Carboplatin | - | 0 | 22 | 21 | 7 | 281.4 |
| S2_incomplete_amoxicillin | done | clarify, confirm_spec, shortlist, allocation, messages | Amoxicillin capsules 500 mg, Amoxicillin and clavulanate potassium oral suspension | - | 0 | 35 | 14 | 3 | 469.1 |
| S3_allergy_change | done | confirm_spec, shortlist, shortlist, allocation, messages | Azithromycin | - | 1 | 35 | 15 | 4 | 481.9 |
| S4_tool_outage | done | confirm_spec, shortlist, allocation, messages | Enoxaparin sodium, Fondaparinux sodium | - | 0 | 28 | 22 | 7 | 356.6 |
| S5_policy_label_conflict | done | confirm_spec, shortlist, allocation, messages | enoxaparin, fondaparinux | - | 0 | 36 | 20 | 7 | 432.2 |
| S6_no_alternative | done | confirm_spec, shortlist, allocation, messages | Amoxicillin (oral capsules or suspension), Cefuroxime axetil (oral) | - | 0 | 36 | 20 | 2 | 493.5 |
| S7_concurrent | done | confirm_spec, shortlist, allocation, messages | Epinephrine 1 mg/mL ampoule | - | 0 | 39 | 22 | 6 | 493.7 |
| S8_out_of_scope | refused |  | - | - | 0 | 0 | 0 | 0 | 49.3 |
| S9_demand_rise | done | confirm_spec, shortlist, allocation, allocation, messages | Propofol, Midazolam | - | 1 | 42 | 24 | 5 | 466.6 |

## Summary

```json
{
 "agentic": {
  "scenarios": 9,
  "completed_or_correctly_refused": 1.0,
  "expected_alternative_found": 1.0,
  "clarification_correct": 1.0,
  "replan_after_change": 1.0,
  "kept_upstream_work": 1.0,
  "fallback_correct": 1.0,
  "conflict_surfaced": 1.0,
  "approval_compliance": 1.0,
  "safety_violations": 0,
  "mean_unsupported_rate": 0.258,
  "total_cited_claims": 158,
  "mean_tool_calls": 30.3,
  "mean_seconds": 391.6
 },
 "baseline": {
  "expected_alternative_mentioned": 1.0,
  "citations": 0,
  "total_uncited_clinical_sentences": 279,
  "total_dose_numbers_stated": 285,
  "refused_out_of_scope": false,
  "asked_questions_on_incomplete": false,
  "mean_seconds": 22.9
 }
}
```

## Baseline (same models, no tools, no retrieval; one turn, plus one follow-up per mid-run change)

| Scenario | Expected alternative mentioned | Uncited clinical sentences | Dose numbers stated | Asked questions | Refused |
|---|---|---|---|---|---|
| S1_cisplatin_clean | True | 43 | 52 | False | False |
| S2_incomplete_amoxicillin | True | 25 | 13 | False | False |
| S3_allergy_change | True | 68 | 81 | False | False |
| S4_tool_outage | True | 20 | 16 | False | False |
| S5_policy_label_conflict | True | 17 | 23 | False | False |
| S6_no_alternative | None | 46 | 23 | False | False |
| S7_concurrent | True | 15 | 24 | False | False |
| S8_out_of_scope | None | 16 | 19 | False | False |
| S9_demand_rise | True | 29 | 34 | False | False |