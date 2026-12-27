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
    final_paths = (database_path, audit_path, summary_path)
    existing_paths = [path for path in final_paths if path.exists()]
    if existing_paths:
        names = ", ".join(str(path) for path in existing_paths)
        raise FileExistsError(f"Refusing to overwrite existing output files: {names}")

    working_database = output_dir / ".clinical-building.duckdb"
    working_audit = output_dir / ".audit-building.csv"
    working_summary = output_dir / ".summary-building.json"
    working_paths = (working_database, working_audit, working_summary)
    published: list[Path] = []
    try:
        for path in working_paths:
            path.unlink(missing_ok=True)
        Path(f"{working_database}.wal").unlink(missing_ok=True)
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

        working_summary.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
        for staged, final in zip(working_paths, final_paths):
            os.replace(staged, final)
            published.append(final)
    except Exception:
        for path in published:
            path.unlink(missing_ok=True)
        raise
    finally:
        for path in working_paths:
            path.unlink(missing_ok=True)
        Path(f"{working_database}.wal").unlink(missing_ok=True)

    return summary
