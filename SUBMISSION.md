# Mini Clinical Data Platform

## Design and research answer

A small Python CLI delegates to an application pipeline; domain rules stay separate from the DuckDB adapter. DuckDB performs set-based processing of the four CSV files. The query counts patients with SNOMED `44054006` on any date, metformin on the earliest medication start date, age 18 or older on that date, and HbA1c LOINC `4548-4` above 5.7% on a later calendar date.

## One feature of our own: date-shift invariance gate

The brief's date-shifting bonus inspired a gate that compares exact eligible patient sets before and after shifting. It stops publication if membership changes, even when the aggregate answer would remain the same.

## Data handling, limits, and omissions

The database stores surrogate patient IDs and shifted dates; names, addresses, source IDs, and raw row numbers are not exported. Every rejected or removed row gets an `audit.csv` reason and per-run opaque reference; `summary.json` reports reason totals. The pipeline handles duplicates, invalid dates, unknown patients, incompatible units, missing values, and impossible intervals. Medication ingredient combinations and observed brand-only labels are normalized without guessing unknown brand mappings.

Pseudonyms are stable across records and rebuilds using a private key kept in the output directory; protect that key to prevent cross-run linkage. Counts below 10 are suppressed. Repeated overlapping queries can still reveal people; query-history controls and a privacy budget were left out because the brief asks only for an explanation of this risk. Broader medication vocabularies would need a terminology source.

On the supplied synthetic data, the pipeline returned **66** and verified date-shift invariance. It retained 3,539 patients, 35,874 conditions, 371,046 medications, and 1,456,728 observations. The audit recorded 94 duplicate medications, 9,041 duplicate observations, 14,640 incompatible-unit observations, and 70 invalid medication intervals.

## Demo and AI use

Captured CLI and test output is in [DEMO.md](DEMO.md). [AI_LOG.md](AI_LOG.md) records how Codex was used, what it got wrong, and what changed.
