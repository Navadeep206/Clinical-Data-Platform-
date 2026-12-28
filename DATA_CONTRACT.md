# Clinical data input contract

This document records the input contract and observed profile for the synthetic Synthea Coherent dataset used with the Dumroo challenge. The counts below describe the supplied dataset snapshot, not limits or guarantees for future data.

## Files and fields

The input directory must contain four headered CSV files. Extra source columns are ignored. Column names are matched case-insensitively; the pipeline accepts the aliases listed here.

| File | Fields used | Meaning and handling |
| --- | --- | --- |
| `patients.csv` | `Id` / `PATIENT`, `BIRTHDATE` / `BIRTH_DATE`, `DEATHDATE` / `DEATH_DATE` | Patient key and birth date are required. Death date may be blank. A nonblank invalid date is audited and stored as null. |
| `conditions.csv` | `PATIENT` / `Id`, `CODE` / `LOINC` / `RxNorm`, `START`, `STOP` / `END` | Patient reference, code, and start date are required. Stop date may be blank. |
| `medications.csv` | `PATIENT` / `Id`, `CODE` / `LOINC` / `RxNorm`, `DESCRIPTION` (or `VALUE`), `START`, `STOP` / `END` | Patient reference, code, and start date are required. Stop date may be blank. Description drives the normalized drug name. |
| `observations.csv` | `PATIENT` / `Id`, `CODE` / `LOINC` / `RxNorm`, `DATE`, `VALUE`, `UNITS` / `UNIT` | Patient reference, code, and date are required. Values are retained as text and also safely parsed as numbers when possible. Unit may be blank only when no numeric unit inference is needed or a canonical unit is available. |

CSV fields are loaded as text first. Dates accept date or timestamp text and are reduced to calendar dates; malformed required dates are audited and excluded. Optional date fields that are blank become null. Observation values are retained only when they parse as finite numbers; arbitrary free text is discarded and counted in the audit to reduce the chance of persisting identifiers embedded in clinical notes.

## Keys and row handling

- Patient source IDs must be present and unique. For duplicate IDs, the first row with a valid birth date is retained and later rows are audited.
- A death date before birth is nulled and audited. Condition and medication rows with a stop date before their start date are audited and excluded.
- Each child row must reference a retained patient. Unknown or blank references, missing codes, and invalid required dates are audited and excluded.
- Conditions are deduplicated by patient, code, start date, and stop date.
- Medications are deduplicated by patient, code, start date, stop date, and normalized drug name.
- Observations are deduplicated by patient, code, date, normalized value, and canonical unit.
- `audit.csv` contains one entry for each rejected or removed row. It includes the source file and reason plus a keyed opaque record reference; it omits raw row numbers and patient IDs. `summary.json` contains aggregate totals by reason. Patient IDs and audit references remain stable when rerunning with the same private output key. To resolve a reference locally, `clinical-platform audit locate` reads its source file from the audit export and scans that original CSV only, then prints the matching file and row; the exported audit stays free of row numbers and patient IDs. The key file is `.clinical-platform.key` in the output directory; keep it private and do not submit or share it.

## Value and unit normalization

- Observation units are trimmed and matched without regard to case for known aliases. `percent` and `percentage` become `%`; `mg/dl`, `mmol/l`, and `mmol/mol` are normalized to their standard display; `[iU]/L` becomes `U/L`.
- HbA1c LOINC `4548-4` is defined in `%`.
- For other codes, the most frequent nonblank normalized unit across unique finite numeric observations is canonical. If multiple units tie for the highest frequency, the code has no inferred canonical unit: numeric rows with a unit are audited as `ambiguous_canonical_unit` and excluded. Rows with a different uniquely canonical unit are audited, except `10834-0` values in `g/dL`, which are converted to `g/L` by multiplying by 10. Non-finite conversion results are audited and excluded.
- A blank unit inherits a canonical unit when one exists. A numeric row with no unit and no canonical unit is audited. Blank observation values are audited as `missing_observation_value`; nonnumeric finite text and non-finite numeric values have distinct reasons. These rows are excluded before deduplication and canonical-unit voting.
- LOINC `33914-3` has two clinically different source units, `mL/min/{1.73_m2}` and `mL/min`. The majority unit is selected as canonical; rows in the other scale are audited and excluded rather than converted.
- Medication descriptions are reduced to ingredient names by removing strengths, dosage forms, and bracketed brand suffixes. Brand-only labels observed in this supplied dataset have explicit ingredient aliases. Unknown brand-only labels are retained without a guessed ingredient mapping; broader production use requires a terminology source.
- An optional `medication_aliases.csv` in the input folder can supply exact-label mappings using `source_label`, `ingredient_names`, `terminology_source`, and `terminology_version` columns. Every mapping requires provenance; conflicting mappings are rejected. This lets a team add labels from its licensed or otherwise authoritative terminology release without network lookups during ingestion.

## Observed profile

| File | Source rows | Blank fields observed |
| --- | ---: | --- |
| `patients.csv` | 3,539 | `DEATHDATE`: 2,000 |
| `conditions.csv` | 35,874 | `STOP`: 22,007 |
| `medications.csv` | 371,210 | `STOP`: 11,819 |
| `observations.csv` | 1,480,409 | `UNITS`: 51,831; `VALUE`: 0 |

Across the four source files, patient IDs, child patient references, codes, and required dates were nonblank in this profile. Medication descriptions were nonblank. The blank death and stop dates are expected open-ended values, not rejected rows. No observation units were imputed in this dataset.

| Accepted table | Rows | Profile notes |
| --- | ---: | --- |
| Patients | 3,539 | All source patients retained. |
| Conditions | 35,874 | No duplicate condition rows removed. |
| Medications | 371,046 | 94 duplicate rows and 70 stop-before-start intervals removed; 28,062 normalized metformin rows. |
| Observations | 1,355,880 | 108,308 nonnumeric rows, 1,581 duplicates, and 14,640 incompatible-unit rows excluded. |

For `33914-3`, 17,164 observations use `mL/min/{1.73_m2}` and 14,640 use `mL/min`; the latter are excluded under the canonical-unit rule. For HbA1c `4548-4`, all 31,234 source rows use `%`.

Nonnumeric and non-finite observation values are excluded from the persisted table and do not vote for a code's canonical unit. The `non_numeric_observation_rows_excluded` metric counts only rows with a known patient and valid code/date. One row can match more than one validation rule; audit export keeps one deterministic primary reason per affected source row. Audit rows are sorted by opaque reference, not source row, so file order does not reveal source order. Imputed-unit metrics count retained, deduplicated observations only. Drug normalization retains each known ingredient in a combination, and `count --kind drug` matches an individual ingredient component.

## Persistence boundary

Source patient IDs are used only in temporary staging and joins. Permanent tables and generated outputs use keyed surrogate patient IDs and shifted dates; direct identifiers and source IDs are not persisted. The private `.clinical-platform.key` is generated once per output directory with owner-only permissions so pseudonyms remain stable across rebuilds. Existing loose POSIX permissions are repaired to owner-only; symlinked keys and keys owned by another user are rejected. Preserve source data, generated database/audit outputs, and the key outside version control.

Interactive `count` results use patient-level Laplace differential privacy with sensitivity one, ε=0.1 per distinct patient cohort, ε=1.0 total per output directory, and δ=0. Results are rounded and clamped to nonnegative integers; suppression is based on that noisy count. The private SQLite ledger memoizes each patient set so repeated queries return the same result and spend no additional budget. The mechanism fails closed when the total budget is spent. It covers interactive `count` releases only: the exact challenge answer emitted by `run` and access to the persisted pseudonymous row-level database are outside this DP boundary. Keep the private key and ledger together and protected.
