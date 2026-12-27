# Demo

Captured from the supplied synthetic dataset using the project virtual environment.

```console
$ .venv312/bin/clinical-platform run --data-dir ./data/coherent-clinical-data-csv --output-dir ./build-followup-review
Research answer: 66
Outputs: /Users/navadeepguduru/Documents/Codex/2026-12-27/ou/outputs/clinical-data-platform/build-followup-review

$ .venv312/bin/clinical-platform count --database ./build-followup-review/clinical.duckdb --kind diagnosis --value 44054006
{"count": 382}

$ .venv312/bin/clinical-platform audit locate --data-dir ./data/coherent-clinical-data-csv --output-dir ./build-followup-review --record-ref 01a374d882e4a87c35713e1123830680b052f792a21eb339a7371d13ef379cbb
{"source_file": "medications.csv", "source_row": 89816}

$ .venv312/bin/python -m unittest discover -s tests -v
test_drug_name_normalization (test_pipeline.DomainTests.test_drug_name_normalization) ... ok
test_aggregate_below_threshold_is_suppressed (test_pipeline.PipelineTests.test_aggregate_below_threshold_is_suppressed) ... ok
test_bad_input_rows_are_audited_without_identifiers (test_pipeline.PipelineTests.test_bad_input_rows_are_audited_without_identifiers) ... ok
test_count_trims_values_and_audit_export_order_is_opaque (test_pipeline.PipelineTests.test_count_trims_values_and_audit_export_order_is_opaque) ... ok
test_incompatible_observation_unit_is_rejected_and_audited (test_pipeline.PipelineTests.test_incompatible_observation_unit_is_rejected_and_audited) ... ok
test_invalid_medication_date_is_rejected_and_audited (test_pipeline.PipelineTests.test_invalid_medication_date_is_rejected_and_audited) ... ok
test_non_numeric_observations_are_excluded_without_false_duplicates (test_pipeline.PipelineTests.test_non_numeric_observations_are_excluded_without_false_duplicates) ... ok
test_opaque_audit_reference_can_locate_source_row_locally (test_pipeline.PipelineTests.test_opaque_audit_reference_can_locate_source_row_locally) ... ok
test_patient_pseudonyms_and_audit_refs_are_stable_across_rebuilds (test_pipeline.PipelineTests.test_patient_pseudonyms_and_audit_refs_are_stable_across_rebuilds) ... ok
test_research_answer_and_date_shift_invariance (test_pipeline.PipelineTests.test_research_answer_and_date_shift_invariance) ... ok
test_unknown_patient_reference_is_rejected_and_audited (test_pipeline.PipelineTests.test_unknown_patient_reference_is_rejected_and_audited) ... ok

----------------------------------------------------------------------
Ran 11 tests in 0.947s

OK
```

## Bad-input responses

The fixture used by the tests injects each case below. The focused tests assert the source file and audit reason; the broader audit test also checks that no source patient IDs appear in generated outputs. Each affected source row now contributes at most one audit event, selected by deterministic reason priority.

| Injected input | Pipeline response | Verified audit result |
| --- | --- | --- |
| Condition refers to an unknown patient | Reject the condition row | `conditions.csv`, `unknown_patient` (1) |
| Medication start is `not-a-date` | Reject the medication row | `medications.csv`, `missing_or_invalid_date` (1) |
| HbA1c observation uses `mg/dL` while code `4548-4` is defined in `%` | Reject the incompatible observation | `observations.csv`, `inconsistent_unit` (included in 2 fixture events) |
| Qualitative observations `Positive` and `Negative` share patient, code, date, and unit | Exclude and audit each nonnumeric row; do not deduplicate them against one another | `non_numeric_value_redacted` for each row; no `duplicate_observation` |
| Non-numeric `10834-0` value uses `g/dL` | Exclude the row consistently with other nonnumeric observations | One audit reason for the row |

The fixture also exercises duplicate rows, impossible date intervals, unitless numeric values, unit conflicts, and a conversion overflow. Their exact reason totals are asserted by `test_bad_input_rows_are_audited_without_identifiers`.
