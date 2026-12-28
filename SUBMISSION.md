# Mini Clinical Data Platform

## Design and research answer

A small Python CLI delegates to an application pipeline; domain rules stay separate from the DuckDB adapter. DuckDB performs set-based processing of the four CSV files. The query counts patients with SNOMED `44054006` on any date, metformin on the earliest medication start date, age 18 or older on that date, and HbA1c LOINC `4548-4` above 5.7% on a later calendar date.

## One feature of our own: privacy-preserving audit locator

The requirement to explain every rejected row suggested an audit trail, while the privacy requirement ruled out exporting source IDs and row numbers. The `audit locate` command resolves a stable opaque reference against local source files and a private key, returning the matching file and row only on request. The source row stays out of exported files. The date-shift invariance gate is another safeguard: it compares exact eligible patient sets before and after shifting and stops publication if membership changes.

## Data handling, limits, and omissions

The database stores surrogate patient IDs and shifted dates; names, addresses, source IDs, and raw row numbers are not exported. Every rejected or removed row gets an `audit.csv` reason and stable opaque reference; `audit locate` resolves it against local source files. `summary.json` reports reason totals. The pipeline handles duplicates, invalid dates, unknown patients, incompatible units, missing values, and impossible intervals. All 164 distinct medication descriptions in the supplied snapshot produce a nonblank normalized label. Known brand-only products use explicit aliases; teams can extend exact-label resolution with a provenance-tagged `medication_aliases.csv` from an authoritative terminology release. Unknown brands without a mapping are retained without guessing. `scripts/verify_research_answer.py` independently streams the raw CSVs and checks the full-data answer without importing the pipeline or its normalization code. The demo includes that independent check and injected bad-input responses.

Pseudonyms are stable across records and rebuilds using a private key kept in the output directory; protect that key to prevent cross-run linkage. Interactive `count` releases use patient-level Laplace differential privacy: count sensitivity is one patient, each distinct cohort spends ε=0.1, and the persistent output-directory budget is ε=1.0 with δ=0. Identical patient sets are memoized, and the under-10 decision is made from the noisy count. This composes across adaptive count queries and allows at most 10 distinct releases before failing closed. The mechanism covers the interactive `count` command; the challenge's exact research answer and the persisted pseudonymous row-level database are outside this DP release boundary. Broader medication vocabularies still need an authoritative terminology source.

On the supplied synthetic data, the pipeline returned **66** and verified date-shift invariance. It retained 3,539 patients, 35,874 conditions, 371,046 medications, and 1,355,880 numeric observations. The audit records one outcome per affected source row: 108,308 nonnumeric observations excluded, 1,581 duplicate observations, 14,640 incompatible-unit observations, 94 duplicate medications, and 70 invalid medication intervals.

## Demo and AI use

Captured CLI, independent source-CSV validation, and test output is in [DEMO.md](DEMO.md). [AI_LOG.md](AI_LOG.md) records how Codex was used, what it got wrong, and what changed.
