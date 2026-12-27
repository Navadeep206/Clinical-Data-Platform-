# Mini Clinical Data Platform

## Design

The CLI delegates to one application pipeline. Domain rules stay separate from the DuckDB adapter, which uses set-based SQL to ingest the four CSV files. The output database stores only surrogate patient IDs and shifted dates; names, addresses, source IDs, and other direct identifiers remain in temporary staging tables and are not written to outputs.

The query follows the brief: SNOMED `44054006` at any date, earliest metformin start, age at least 18 on that date, and LOINC `4548-4` greater than 5.7% on a later calendar date. A per-run patient-specific date offset is applied across every retained date. For patients with metformin, the chosen shift preserves their age-eligibility result at the 18-year boundary. The pipeline then compares exact cohort membership before and after shifting and fails if it changes.

## One feature of our own: date-shift invariance gate

The challenge's requirement to shift patient dates while preserving the research result inspired an automated invariance gate. The pipeline runs the cohort query against the validated unshifted staging data and again against the shifted, pseudonymized tables. It stops before publishing outputs if the exact eligible patient sets differ. This catches membership changes even when offsetting changes would leave the aggregate counts equal.

## Data handling and limits

Invalid dates, unknown patient references, missing required codes, duplicate rows, and incompatible units each receive an `audit.csv` entry with the reason and a per-run opaque record reference. Raw row numbers and patient IDs are not exported. `summary.json` reports totals by reason. Blank optional dates become null. Blank observation units inherit the most common unit for that LOINC code. HbA1c is fixed to `%`; other incompatible units are rejected. Medication names retain ingredient combinations while strengths and dosage forms are removed. Brand-only labels observed in the supplied dataset have explicit ingredient aliases; unknown brand-only labels are not guessed.

Aggregate queries suppress counts below 10. This does not prevent differencing across repeated overlapping queries; a production API should track query history and deny risky combinations or use a privacy budget.

Patient pseudonyms are stable across records and tables within a run. A fresh key is discarded after each run, so separate runs cannot be linked by patient ID.

The supplied synthetic dataset completed successfully: 3,539 patients, 35,874 conditions, 371,210 medication rows, and 1,480,409 observations. After validation and deduplication, the output contains 3,539 patients, 35,874 conditions, 371,046 medications, and 1,456,728 observations. The query returned **66**. The audit records 94 duplicate medications, 9,041 duplicate observations, 14,640 incompatible-unit observations, and 70 medication intervals whose stop date precedes their start date. The date-shift invariant passed.

## Demo

Captured with the supplied dataset and the project virtual environment active. The synthetic tests exercise unknown patients, invalid dates, incompatible and missing units, duplicate rows, impossible intervals, conversion overflow, and a count below the privacy threshold.

```console
$ .venv312/bin/clinical-platform run --data-dir ./data/coherent-clinical-data-csv --output-dir ./build-current-final
Research answer: 66
Outputs: /Users/navadeepguduru/Documents/Codex/2026-12-27/ou/outputs/clinical-data-platform/build-current-final

$ .venv312/bin/clinical-platform count --database ./build-current-final/clinical.duckdb --kind diagnosis --value 44054006
{"count": 382}

$ .venv312/bin/python -m unittest discover -s tests -v
test_drug_name_normalization (test_pipeline.DomainTests.test_drug_name_normalization) ... ok
test_aggregate_below_threshold_is_suppressed (test_pipeline.PipelineTests.test_aggregate_below_threshold_is_suppressed) ... ok
test_bad_input_rows_are_audited_without_identifiers (test_pipeline.PipelineTests.test_bad_input_rows_are_audited_without_identifiers) ... ok
test_research_answer_and_date_shift_invariance (test_pipeline.PipelineTests.test_research_answer_and_date_shift_invariance) ... ok

----------------------------------------------------------------------
Ran 4 tests in 0.249s

OK
```

## AI use

Codex helped translate the brief into the implementation and documentation. Its first plan treated the nine phases as separate builds; that was revised to one small layered package. `AI_LOG.md` records the AI use and final verification.
