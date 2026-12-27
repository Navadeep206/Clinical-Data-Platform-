# AI use log

- **Tool used:** Codex, for requirements breakdown, architecture discussion, implementation, and documentation.
- **What it helped with:** proposing a compact Python/DuckDB layout, translating the cohort definition into SQL, and making row-level audit and privacy suppression explicit.
- **What AI got wrong:** it initially misread a planning message as permission to begin implementation. The work was paused; implementation started only after the repository and commit request were provided.
- **What changed or was rejected:** the code stays in one small package with a CLI, application orchestration, pure domain rules, and one DuckDB adapter. A larger framework and row-by-row CSV processing were rejected. Unit handling was tightened so HbA1c uses `%` and incompatible units are audited.
- **Verification:** both synthetic acceptance tests passed, covering unknown patients, an impossible date, incompatible units, duplicates, under-10 suppression, and date-shift invariance. A full run matched all four brief row counts and returned 66; the audit contained only duplicate medication, duplicate observation, and inconsistent-unit reasons. The sanitized database schema contains no source IDs, names, or addresses. The documented input profile and normalization rules were checked against the supplied dataset and generated audit.
