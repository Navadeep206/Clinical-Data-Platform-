# Clinical Data Platform

A small Python and DuckDB pipeline for the Dumroo clinical-data challenge. The code uses DuckDB SQL for bulk CSV processing; Python handles orchestration, keyed pseudonyms, output files, and the CLI.

The source data is the synthetic Synthea Coherent Data Set from MITRE, licensed CC BY 4.0. It is not included in this repository.

## Run

```bash
python3.11 -m venv .venv
source .venv/bin/activate
pip install .
clinical-platform run --data-dir /path/to/coherent-clinical-data-csv --output-dir build
```

The input directory must contain `patients.csv`, `conditions.csv`, `medications.csv`, and `observations.csv`. The pipeline refuses to overwrite any existing output artifact. Each run uses a unique staging directory and serializes publishers for the same output directory using a persistent hidden lock file. The database and audit are renamed into place first; `summary.json` is published last and marks a complete output set. A private `.clinical-platform.key` is created in the output directory with owner-only permissions and reused for stable pseudonyms and audit references when rebuilding that output set. Keep the key private; it is ignored by Git.

## Aggregate query interface

Interactive counts use patient-level differential privacy. Each new distinct patient cohort spends ε=0.1 from a persistent ε=1.0 budget for that output directory (pure ε-DP, δ=0). Laplace noise with scale 10 is added to the distinct-patient count; nonnegative rounding and the under-10 suppression decision are applied to the noisy value. Repeating the exact same cohort returns the same memoized response without spending more budget. At most 10 distinct cohorts can be released before the CLI fails closed. These guarantees apply to the interactive `count` command only; the required exact research answer and the locally persisted pseudonymous row-level database are outside this DP mechanism.

```bash
clinical-platform count --kind diagnosis --value 44054006
clinical-platform count --kind drug --value metformin
clinical-platform count --kind lab --value 4548-4 --greater-than 5.7
```

Run the included synthetic bad-input scenarios with:

```bash
python -m unittest discover -s tests -v
```

To resolve an opaque audit reference against the original CSVs without adding source row numbers to exported files:

```bash
clinical-platform audit locate --data-dir /path/to/coherent-clinical-data-csv \
  --output-dir build --record-ref <record-ref-from-audit.csv>
```

The lookup prints only the source filename and row number. It requires the original input files and the private `.clinical-platform.key` for that output directory.

## Rules and safeguards

- The research cohort uses SNOMED `44054006` at any date, the earliest metformin start date, age 18 or older on that date, and an HbA1c value over 5.7% on a later calendar date.
- Dates are parsed to calendar dates before a per-run patient-specific shift is applied to every date in all four files. For patients with metformin, the shift is chosen to preserve the age-eligibility result at the 18-year boundary; the pipeline then compares exact cohort membership and stops if anything else changes.
- Patient IDs are replaced with keyed surrogate IDs that stay stable across rebuilds using the same private output key. Names, addresses, and other direct identifiers are never copied into permanent tables or output files.
- `audit.csv` contains one entry per rejected or removed row, with its source file, reason, and stable opaque record reference. It does not expose source IDs or raw row numbers. `summary.json` retains aggregate counts by reason. Optional missing stop/death dates become null.
- HbA1c code `4548-4` is normalized to `%`. For other tests, the most common normalized unit among unique observations is used; blank units inherit it, while incompatible units and numeric rows with no inferable unit are rejected and audited.
- Equivalent enzyme units `[iU]/L` and `U/L` are unified. The `10834-0` values in `g/dL` are converted to `g/L`. For LOINC `33914-3`, `mL/min` and `mL/min/{1.73_m2}` have different clinical meaning, so the minority unit is audited and excluded rather than guessed into the indexed scale.
- Drug descriptions are normalized to ingredient names: strengths and dosage forms are removed, ingredient combinations are retained, and brand-only products observed in the supplied dataset use explicit aliases. Unknown brand-only names remain visible rather than being guessed; a production deployment with other medication vocabularies needs a terminology source.
- The output database contains pseudonymized clinical data. Keep it local and do not commit it or the source data.
- Patient IDs and audit references are HMAC-derived with a private output key. The hidden key file must be retained for stable identifiers across rebuilds and protected from anyone who should not be able to correlate records.
- Observation values that are not finite numbers, including values that overflow during unit conversion, are discarded and counted in the audit; free text is not persisted.
- The interactive count CLI uses a private local privacy ledger. Each distinct cohort spends ε=0.1 of a persistent ε=1.0 pure-DP budget; repeats return the same memoized noisy response. Suppression is based on the noisy count. The exact answer emitted by `run` and access to the pseudonymous row-level database are not covered by this count-query guarantee.

## Architecture

`cli.py` is the interface, `application.py` orchestrates use cases, `domain.py` contains shared unit/date rules, and `medication_terms.py` contains medication-label rules plus explicit aliases. Add an optional provenance-tagged `medication_aliases.csv` to the input folder to map additional exact labels. Unknown brands are not assigned ingredients without an authoritative mapping. `infrastructure.py` coordinates focused table builders in `ingestion/`; `queries.py` owns aggregate queries and reports; and `privacy_ledger.py` provides noisy, budgeted releases for interactive counts. See [DATA_CONTRACT.md](DATA_CONTRACT.md) and [ARCHITECTURE.md](ARCHITECTURE.md) for details.

## AI log

See [AI_LOG.md](AI_LOG.md). Review and update it with the team’s own verification and accepted or rejected suggestions before submission.
