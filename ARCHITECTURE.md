# Architecture boundaries

The project is a small, single-process Python CLI backed by DuckDB. It uses four modules with explicit jobs; it does not need a web layer, service framework, or generic repository abstraction for the current challenge.

## Module ownership

| Module | Owns | Keep out |
| --- | --- | --- |
| `cli.py` | Argument parsing, command selection, user-facing output, and exit codes. | SQL, CSV transformation rules, and clinical policy. |
| `application.py` | The `run` and `count` use cases: coordinates pipeline execution, invariant checks, output publishing, and aggregate queries. | DuckDB query details and CSV column mapping. |
| `domain.py` | Small deterministic rules that are independent of storage, such as unit aliases and patient date-shift calculation. | Filesystem, DuckDB, CLI, and framework dependencies. |
| `infrastructure.py` | CSV schema adaptation, DuckDB staging and set-based transformations, persistence, and SQL execution. | CLI formatting, process handling, and filesystem publication orchestration. |

## Current dependency direction

```mermaid
flowchart TD
    CLI[cli.py] --> APP[application.py: run and count use cases]
    APP --> STORE[infrastructure.py]
    STORE --> DOMAIN[domain.py]
```

Both CLI commands call application use cases. The application layer owns sequencing and policy; `DuckDBStore` owns SQL execution and persistence. Dependency direction must not reverse: domain code never imports application, infrastructure, or CLI modules.

## Data flow and persistence boundary

```mermaid
flowchart LR
    CSV[Four source CSV files] --> RAW[Temporary DuckDB staging]
    RAW --> CLEAN[Validated and normalized temporary tables]
    CLEAN --> DB[Persistent pseudonymous clinical tables]
    RAW --> AUDIT[Aggregated audit counts]
    DB --> SUMMARY[summary.json]
```

Raw identifiers are needed to join source files, so they stay in temporary staging tables. Persistent clinical tables contain per-run keyed surrogate patient IDs and shifted dates. Audit outputs contain reason totals only; they do not retain source row locations or raw values. The source dataset and generated database are local inputs/outputs, not repository assets.

## Change rules

- Keep bulk ingestion and deduplication set-based in DuckDB SQL; do not add Python loops over clinical rows.
- Put storage-independent decisions in `domain.py` only when they are small and directly reusable. Keep CSV- and SQL-specific behavior in `infrastructure.py`.
- Keep the pipeline sequence and output lifecycle in `application.py`; keep presentation and process exit behavior in `cli.py`.
- Bind user-provided values in SQL. Any dynamic identifier must come from a fixed allowlist or be safely quoted.
- Add a module or abstraction only when it owns a distinct responsibility used by more than one path. Avoid splitting the current short workflow into pass-through layers.
- Preserve the raw-to-persistent privacy boundary and exact cohort-membership date-shift check when changing ingestion or query behavior.

## Smallest useful test boundary

Test pure unit/date rules in isolation, test DuckDB transformations with tiny synthetic CSV fixtures, and test CLI output only at the command boundary. Full-dataset profiling is a manual integration check and does not replace deterministic fixture tests.
