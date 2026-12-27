# Demo

Captured from the supplied synthetic dataset using the project virtual environment.

```console
$ .venv312/bin/clinical-platform run --data-dir ./data/coherent-clinical-data-csv --output-dir ./build-after-query-split
Research answer: 66
Outputs: /Users/navadeepguduru/Documents/Codex/2026-12-27/ou/outputs/clinical-data-platform/build-after-query-split

$ .venv312/bin/clinical-platform count --database ./build-after-query-split/clinical.duckdb --kind diagnosis --value 44054006
{"count": 382}

$ .venv312/bin/clinical-platform audit locate --data-dir ./data/coherent-clinical-data-csv --output-dir ./build-after-query-split --record-ref 3fc1f4ff1ba894bfb6740e25d10785b9dd7aa6e32b6ab4a497b8b2cc8f69b0bb
{"source_file": "medications.csv", "source_row": 769}

$ .venv312/bin/python -m unittest discover -s tests -v
test_drug_name_normalization (test_pipeline.DomainTests.test_drug_name_normalization) ... ok
test_aggregate_below_threshold_is_suppressed (test_pipeline.PipelineTests.test_aggregate_below_threshold_is_suppressed) ... ok
test_bad_input_rows_are_audited_without_identifiers (test_pipeline.PipelineTests.test_bad_input_rows_are_audited_without_identifiers) ... ok
test_incompatible_observation_unit_is_rejected_and_audited (test_pipeline.PipelineTests.test_incompatible_observation_unit_is_rejected_and_audited) ... ok
test_invalid_medication_date_is_rejected_and_audited (test_pipeline.PipelineTests.test_invalid_medication_date_is_rejected_and_audited) ... ok
test_opaque_audit_reference_can_locate_source_row_locally (test_pipeline.PipelineTests.test_opaque_audit_reference_can_locate_source_row_locally) ... ok
test_patient_pseudonyms_and_audit_refs_are_stable_across_rebuilds (test_pipeline.PipelineTests.test_patient_pseudonyms_and_audit_refs_are_stable_across_rebuilds) ... ok
test_research_answer_and_date_shift_invariance (test_pipeline.PipelineTests.test_research_answer_and_date_shift_invariance) ... ok
test_unknown_patient_reference_is_rejected_and_audited (test_pipeline.PipelineTests.test_unknown_patient_reference_is_rejected_and_audited) ... ok

----------------------------------------------------------------------
Ran 9 tests in 0.765s

OK
```

## Bad-input responses

The fixture used by the tests injects each case below. The focused tests assert the source file and audit reason; the broader audit test also checks that no source patient IDs appear in generated outputs.

| Injected input | Pipeline response | Verified audit result |
| --- | --- | --- |
| Condition refers to an unknown patient | Reject the condition row | `conditions.csv`, `unknown_patient` (1) |
| Medication start is `not-a-date` | Reject the medication row | `medications.csv`, `missing_or_invalid_date` (1) |
| HbA1c observation uses `mg/dL` while code `4548-4` is defined in `%` | Reject the incompatible observation | `observations.csv`, `inconsistent_unit` (included in 2 fixture events) |

The fixture also exercises duplicate rows, impossible date intervals, unitless numeric values, unit conflicts, and a conversion overflow. Their exact reason totals are asserted by `test_bad_input_rows_are_audited_without_identifiers`.
