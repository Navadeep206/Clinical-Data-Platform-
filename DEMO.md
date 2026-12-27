# Demo

Captured from the supplied synthetic dataset using the project virtual environment.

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
