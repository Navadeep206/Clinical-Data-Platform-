"""Pipeline use case; infrastructure details stay in DuckDBStore."""

from __future__ import annotations

import json
import os
from pathlib import Path

from clinical_platform.infrastructure import DuckDBStore


def run_pipeline(data_dir: Path, output_dir: Path) -> dict:
    data_dir = data_dir.expanduser().resolve()
    output_dir = output_dir.expanduser().resolve()
    output_dir.mkdir(parents=True, exist_ok=True)

    database_path = output_dir / "clinical.duckdb"
    audit_path = output_dir / "audit.csv"
    summary_path = output_dir / "summary.json"
    if database_path.exists():
        raise FileExistsError(f"Refusing to overwrite {database_path}; choose a new output directory.")

    working_database = output_dir / ".clinical-building.duckdb"
    working_audit = output_dir / ".audit-building.csv"
    if working_database.exists():
        working_database.unlink()
    try:
        working_audit.unlink(missing_ok=True)
        store = DuckDBStore(working_database)
        try:
            store.build(data_dir)
            raw_answer, shifted_answer = store.verify_date_shift_invariance()
            if raw_answer != shifted_answer:
                raise RuntimeError("Date shifting changed the research answer.")

            count = shifted_answer
            summary = store.summary(count)
            store.export_audit(working_audit)
        finally:
            store.close()
    except Exception:
        working_database.unlink(missing_ok=True)
        working_audit.unlink(missing_ok=True)
        raise

    os.replace(working_database, database_path)
    os.replace(working_audit, audit_path)
    summary_path.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    return summary
