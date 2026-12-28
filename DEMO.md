# Demo

Captured from the supplied synthetic dataset using the project virtual environment.

```console
$ .venv312/bin/clinical-platform run --data-dir ./data/coherent-clinical-data-csv --output-dir ./build-score-final4
Research answer: 66
Outputs: /Users/navadeepguduru/Documents/Codex/2026-12-27/ou/outputs/clinical-data-platform/build-score-final4

$ .venv312/bin/python scripts/verify_research_answer.py --data-dir ./data/coherent-clinical-data-csv --summary ./build-score-final4/summary.json
Independent source-CSV answer: 66
Pinned supplied-snapshot reference: 66
Pipeline summary answer: 66
PASS: independent source-CSV answer matches the pipeline

$ .venv312/bin/clinical-platform count --database ./build-score-final4/clinical.duckdb --kind diagnosis --value 44054006
{"count": 373}
$ .venv312/bin/clinical-platform count --database ./build-score-final4/clinical.duckdb --kind diagnosis --value 44054006
{"count": 373}
$ .venv312/bin/clinical-platform count --database ./build-score-final4/clinical.duckdb --kind drug --value metformin
{"count": 180}

The `count` results above include Laplace noise (scale 10); the repeated diagnosis cohort returns its memoized release.

$ .venv312/bin/clinical-platform audit locate --data-dir ./data/coherent-clinical-data-csv --output-dir ./build-score-final4 --record-ref 00064afd4a679e8565c7e844f8b9d9ffd66cba2f8278081a217722db8959fe80
{"source_file": "medications.csv", "source_row": 178914}

$ .venv312/bin/python -m unittest discover -s tests -v
test_drug_name_normalization (test_pipeline.DomainTests.test_drug_name_normalization) ... ok
test_loads_provenance_tagged_aliases_for_unseen_brands (test_pipeline.MedicationCatalogTests.test_loads_provenance_tagged_aliases_for_unseen_brands) ... ok
test_pipeline_uses_alias_catalog_for_an_unseen_label (test_pipeline.MedicationCatalogTests.test_pipeline_uses_alias_catalog_for_an_unseen_label) ... ok
test_aggregate_below_threshold_is_suppressed (test_pipeline.PipelineTests.test_aggregate_below_threshold_is_suppressed) ... ok
test_audit_export_merges_sorted_chunks (test_pipeline.PipelineTests.test_audit_export_merges_sorted_chunks) ... ok
test_audit_locator_uses_csv_parser_rows_when_blank_lines_exist (test_pipeline.PipelineTests.test_audit_locator_uses_csv_parser_rows_when_blank_lines_exist) ... ok
test_bad_input_rows_are_audited_without_identifiers (test_pipeline.PipelineTests.test_bad_input_rows_are_audited_without_identifiers) ... ok
test_cli_count_records_history_and_allows_same_cohort_again (test_pipeline.PipelineTests.test_cli_count_records_history_and_allows_same_cohort_again) ... ok
test_count_trims_values_and_audit_export_order_is_opaque (test_pipeline.PipelineTests.test_count_trims_values_and_audit_export_order_is_opaque) ... ok
test_incompatible_observation_unit_is_rejected_and_audited (test_pipeline.PipelineTests.test_incompatible_observation_unit_is_rejected_and_audited) ... ok
test_invalid_medication_date_is_rejected_and_audited (test_pipeline.PipelineTests.test_invalid_medication_date_is_rejected_and_audited) ... ok
test_non_numeric_observations_are_excluded_without_false_duplicates (test_pipeline.PipelineTests.test_non_numeric_observations_are_excluded_without_false_duplicates) ... ok
test_opaque_audit_reference_can_locate_source_row_locally (test_pipeline.PipelineTests.test_opaque_audit_reference_can_locate_source_row_locally) ... ok
test_patient_pseudonyms_and_audit_refs_are_stable_across_rebuilds (test_pipeline.PipelineTests.test_patient_pseudonyms_and_audit_refs_are_stable_across_rebuilds) ... ok
test_pseudonym_key_permissions_are_repaired_and_symlinks_rejected (test_pipeline.PipelineTests.test_pseudonym_key_permissions_are_repaired_and_symlinks_rejected) ... ok
test_research_answer_and_date_shift_invariance (test_pipeline.PipelineTests.test_research_answer_and_date_shift_invariance) ... ok
test_unknown_patient_reference_is_rejected_and_audited (test_pipeline.PipelineTests.test_unknown_patient_reference_is_rejected_and_audited) ... ok
test_memoizes_releases_and_enforces_composed_epsilon_budget (test_pipeline.PrivacyLedgerTests.test_memoizes_releases_and_enforces_composed_epsilon_budget) ... ok
test_suppression_is_based_on_memoized_noisy_count (test_pipeline.PrivacyLedgerTests.test_suppression_is_based_on_memoized_noisy_count) ... ok

----------------------------------------------------------------------
Ran 19 tests in 5.037s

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
