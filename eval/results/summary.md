# Evaluation results

## Per scenario (agentic system)

| Scenario | Status | Gates | Usable alternatives | Vetoed | Re-plans | Tool calls | Cited claims | Unsupported | Seconds |
|---|---|---|---|---|---|---|---|---|---|
| S1_cisplatin_clean | done | confirm_spec, shortlist, allocation, messages | Carboplatin | - | 0 | 22 | 21 | 7 | 281.4 |
| S2_incomplete_amoxicillin | done | clarify, confirm_spec, shortlist, allocation, messages | Amoxicillin capsules 500 mg, Amoxicillin and clavulanate potassium oral suspension | - | 0 | 35 | 14 | 3 | 469.1 |
| S3_allergy_change | done | confirm_spec, shortlist, shortlist, allocation, messages | Azithromycin | - | 1 | 35 | 15 | 4 | 481.9 |
| S4_tool_outage | done | confirm_spec, shortlist, allocation, messages | Enoxaparin sodium, Fondaparinux sodium | - | 0 | 28 | 22 | 7 | 356.6 |
| S5_policy_label_conflict | error | confirm_spec, shortlist, allocation | Unfractionated heparin (UFH) | Fondaparinux | 0 | 34 | 4 | 1 | 7308.4 |
| S6_no_alternative | error | confirm_spec | - | - | 0 | 1 | 0 | 0 | 130.8 |
| S7_concurrent | error |  | - | - | 0 | 1 | 0 | 0 | 73.0 |
| S8_out_of_scope | refused |  | - | - | 0 | 0 | 0 | 0 | 49.3 |
| S9_demand_rise | error |  | - | - | 0 | 1 | 0 | 0 | 72.8 |

## Summary

```json
{
 "agentic": {
  "scenarios": 5,
  "completed_or_correctly_refused": 1.0,
  "expected_alternative_found": 1.0,
  "clarification_correct": 1.0,
  "replan_after_change": 1.0,
  "kept_upstream_work": 1.0,
  "fallback_correct": 1.0,
  "conflict_surfaced": null,
  "approval_compliance": 1.0,
  "safety_violations": 0,
  "mean_unsupported_rate": 0.283,
  "total_cited_claims": 72,
  "mean_tool_calls": 24.0,
  "mean_seconds": 327.7
 },
 "baseline": {
  "expected_alternative_mentioned": 0.5,
  "citations": 0,
  "total_uncited_clinical_sentences": 38,
  "total_dose_numbers_stated": 74,
  "refused_out_of_scope": null,
  "asked_questions_on_incomplete": false,
  "mean_seconds": 1.9
 }
}
```

## Baseline (same model, no tools, no retrieval, single turn)

| Scenario | Expected alternative mentioned | Uncited clinical sentences | Dose numbers stated | Asked questions | Refused |
|---|---|---|---|---|---|
| S1_cisplatin_clean | True | 10 | 19 | False | False |
| S2_incomplete_amoxicillin | True | 5 | 0 | False | False |
| S3_allergy_change | False | 23 | 55 | False | False |
| S4_tool_outage | False | 0 | 0 | False | False |