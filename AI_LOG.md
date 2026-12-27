# AI use log

## What AI was used for

Codex helped interpret the challenge requirements, discuss a nine-phase plan and a small Python/DuckDB architecture, implement the pipeline and CLI, review edge cases, write focused tests, and prepare the submission and demo. The project uses the supplied synthetic dataset; no real patient data, credentials, or external patient records were used.

## What AI got wrong

- Codex began implementation after a planning discussion even though the user had said not to start. The user corrected this. Work resumed only after the user explicitly requested phases, and the user repeatedly directed the work toward small, maintainable changes instead of a large code dump.
- An early full-data run was not trustworthy: the date-shift path hit a DuckDB `DATE` plus integer type issue, and medication normalization missed descriptions prefixed with `24 HR`. A unit-normalization fixture also had a tie whose expected winner did not match the implementation's deterministic rule. These were fixed, then the full-data demo was regenerated from a fresh run.
- An earlier design could publish or leave partial output on failure. The final pipeline uses serialized publication and checks that the eligible patient set remains identical after date shifting.
- A later edge-case review found that nonnumeric observation rows were audited but still persisted with null values, and that masking their values could make distinct text observations look like duplicates. Those rows are now excluded before deduplication. The same review found multiple audit events for one source row, a source-order side channel in audit export order, and an imputed-unit metric that counted pre-dedup rows; all three now use one deterministic audit outcome per affected source row, opaque-reference ordering, and retained deduplicated rows respectively.
- The edge-case review also found missed combination-drug labels containing metformin after another ingredient, an untrimmed `count --value`, and a redundant observation-date query expression. These are fixed, with regression coverage for combinations, whitespace, and audit order. Cross-query set differencing remains documented as a known privacy limitation because the challenge asks for an explanation and does not require query-history controls.

## User decisions and changes made

The user set the project boundaries: keep the supplied dataset in its chosen location, use nine phases, prioritize clean architecture and maintainability, and address issues as small reviewable changes. The implementation follows a compact package with a CLI, application use cases, domain rules, and a DuckDB adapter. A larger framework and row-by-row CSV processing were not used.

During review, the implementation added or corrected strict date parsing, impossible interval handling, generic ingredient normalization for the observed medication descriptions, consistent observation units, finite-number validation, exact cohort membership checks, per-row rejection/removal audit events, and query suppression below 10. Direct identifiers and source patient IDs are not emitted. Before the stability change below, the project used per-run keyed pseudonyms and opaque audit references. An unknown brand-only medication outside the supplied vocabulary is not mapped by guessing; broader terminology coverage would need a terminology source. Query-history controls for combined-query disclosure are explained as a limitation because the brief asks for that explanation but does not require implementing the controls.

The first review also identified that per-run pseudonym keys made patient IDs and audit references change on every rebuild. That conflicted with the brief's stable-ID requirement. The user asked to address the issues; the pipeline now creates a private, owner-only key in the output directory and reuses it. A regression test rebuilds the same fixture and checks that both patient pseudonyms and audit references remain the same. The tradeoff is documented: retain and protect the hidden key to keep IDs stable; do not submit it.

The review also flagged that opaque audit references were not practically traceable to a source row. To keep row numbers out of published files while making investigations possible, a local `audit locate` command now recomputes references from the original CSVs and the private key, then prints only the matching filename and row number. This became the named feature of our own: it came from reconciling the brief's row-level audit requirement with its privacy requirement. A focused test checks that it locates a known injected unknown-patient condition. The user-facing demo includes a real lookup against the supplied synthetic dataset.

To address the code-quality concern that one adapter mixed ingestion with aggregate query/report behavior, those operations now live in `queries.py` behind `DuckDBQueryService`. CSV staging and normalization remain in `infrastructure.py`; the application layer still owns run sequencing. The separation follows distinct responsibilities and avoids pass-through wrappers.

## Verification evidence

The refreshed full-data demo reports answer **66**, 3,539 patients, 35,874 conditions, 371,046 medications, and 1,355,880 persisted numeric observations. It records 124,693 audit outcomes across the pipeline; each affected source row appears once. The diagnosis count for SNOMED `44054006` is 382. Eleven tests pass, including nonnumeric observation exclusion, combination-drug normalization, trimmed count input, opaque audit ordering, suppression, date-shift invariance, and stable IDs across rebuilds. See [DEMO.md](DEMO.md), [ARCHITECTURE.md](ARCHITECTURE.md), and [DATA_CONTRACT.md](DATA_CONTRACT.md) for evidence and rules.

The tests use a small synthetic fixture derived from the challenge schema. The full supplied-data run and output counts are captured in the demo; the unit tests do not load the entire dataset. AI-generated changes were reviewed against the brief and checked with the recorded test and CLI runs, but the final scoring remains the judges' decision.
