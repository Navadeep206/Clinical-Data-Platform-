# AI use log

- **Tool used:** Codex, for requirements breakdown, architecture discussion, implementation, and documentation.
- **What it helped with:** proposing a compact Python/DuckDB layout, translating the cohort definition into SQL, and making aggregate audit reporting and privacy suppression explicit.
- **What AI got wrong:** it initially misread a planning message as permission to begin implementation. The work was paused; implementation started only after the repository and commit request were provided.
- **What changed or was rejected:** the code stays in one small package with a CLI, application use cases, pure domain rules, and one DuckDB adapter. A larger framework and row-by-row CSV processing were rejected. Final hardening added per-run keyed pseudonyms, aggregate-only audit output, free-text value redaction, finite-number checks, exact cohort-membership verification, strict date parsing, consistent unit conversion, and serialized output publication.
- **Verification:** the two synthetic acceptance tests and full-dataset run were recorded before the final hardening commits. The final hardening changes have not yet been reverified with a fresh CLI or test run. The earlier recorded full run matched all four brief row counts and returned 66.
