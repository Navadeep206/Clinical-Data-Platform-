# Architecture boundaries

The project is a small, single-process Python CLI backed by DuckDB. Its modules have explicit jobs; it does not need a web layer, service framework, or generic repository abstraction for the current challenge.

## Module ownership

| Module | Owns | Keep out |
| --- | --- | --- |
| `cli.py` | Argument parsing, command selection, user-facing output, and exit codes. | SQL, CSV transformation rules, and clinical policy. |
| `application.py` | The `run` and `count` use cases: coordinates pipeline execution, invariant checks, output publishing, and aggregate queries. | DuckDB query details and CSV column mapping. |
| `domain.py` | Small deterministic rules independent of storage, including unit aliases and patient date shifts. | Filesystem, DuckDB, CLI, and framework dependencies. |
| `medication_terms.py` | Strength/form cleanup and explicit brand aliases, with optional exact-label mappings from a provenance-tagged local terminology catalog. | Database access, network lookups, or guessed brand mappings. |
| `infrastructure.py` | DuckDB connection lifecycle, schema adaptation, shared staging helpers, and ingestion orchestration. | Table-specific normalization/audit SQL, CLI formatting, and filesystem publication orchestration. |
| `ingestion/patients.py` | Patient validation, stable pseudonyms, and age-eligibility-preserving date shifts. | Other table normalization and reporting. |
| `ingestion/conditions.py` | Condition validation, deduplication, audit events, and persistence. | Patient or observation normalization. |
| `ingestion/medications.py` | Medication validation, ingredient normalization, deduplication, and persistence. | Patient and observation normalization. |
| `ingestion/observations.py` | Numeric validation, unit inference/conversion, audit events, deduplication, and persistence. | Medication and condition normalization. |
| `privacy_ledger.py` | Memoized Laplace releases and a persistent sequential-composition budget for interactive count queries. | SQL query construction and clinical normalization. |
| `queries.py` | Research-cohort verification, aggregate queries, threshold suppression, summary creation, and audit export. | CSV ingestion and CLI presentation. |
| `sql.py` | Quoting and formatting shared SQL identifier, text, date, and literal expressions. | Clinical policy or query orchestration. |

## Current dependency direction

```mermaid
flowchart TD
    CLI[cli.py] --> APP[application.py: run and count use cases]
    APP --> STORE[infrastructure.py: DuckDBStore]
    STORE --> QUERY[queries.py: DuckDBQueryService]
    STORE --> INGEST[ingestion/*: table-specific builders]
    APP --> PRIVACY[privacy_ledger.py: DP release and epsilon ledger]
    STORE --> DOMAIN[domain.py]
    QUERY --> DOMAIN
    INGEST --> DOMAIN
```

CLI commands call application use cases. The application layer owns sequencing and output publication; `DuckDBStore` owns ingest-side SQL and persistence, while `DuckDBQueryService` owns research and aggregate query behavior. Dependency direction must not reverse: domain code never imports application, infrastructure, queries, or CLI modules.

## Data flow and persistence boundary

```mermaid
flowchart LR
    CSV[Four source CSV files] --> RAW[Temporary DuckDB staging]
    RAW --> CLEAN[Validated and normalized temporary tables]
    CLEAN --> DB[Persistent pseudonymous clinical tables]
    RAW --> AUDIT[Aggregated audit counts]
    DB --> SUMMARY[summary.json]
```

Raw identifiers are needed to join source files, so they stay in temporary staging tables. Persistent clinical tables contain keyed surrogate patient IDs and shifted dates. Audit outputs contain reason totals in the database and opaque row references in `audit.csv`; `audit locate` resolves a reference locally without exporting row numbers or raw values. The source dataset, generated database, and private key are local inputs/outputs, not repository assets.

## Change rules

- Keep bulk ingestion and deduplication set-based in DuckDB SQL; do not add Python loops over clinical rows.
- Put storage-independent decisions in `domain.py` only when they are small and directly reusable. Keep table-specific CSV and SQL behavior in its focused `ingestion/` component; keep connection and orchestration concerns in `infrastructure.py`.
- Keep the pipeline sequence and output lifecycle in `application.py`; keep presentation and process exit behavior in `cli.py`.
- Bind user-provided values in SQL. Any dynamic identifier must come from a fixed allowlist or be safely quoted.
- Keep ingestion and query/report responsibilities separate while avoiding pass-through layers.
- Preserve the raw-to-persistent privacy boundary and exact cohort-membership date-shift check when changing ingestion or query behavior.

## Smallest useful test boundary

Test pure unit/date rules in isolation, test DuckDB transformations with tiny synthetic CSV fixtures, and test CLI output only at the command boundary. Full-dataset profiling is a manual integration check and does not replace deterministic fixture tests.
