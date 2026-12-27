"""Application use cases for pipeline runs and aggregate queries."""

from __future__ import annotations

import fcntl
import json
import os
import tempfile
from pathlib import Path

from clinical_platform.infrastructure import DuckDBStore


def run_pipeline(data_dir: Path, output_dir: Path) -> dict:
    data_dir = data_dir.expanduser().resolve()
    output_dir = output_dir.expanduser().resolve()
    output_dir.mkdir(parents=True, exist_ok=True)

    lock_fd = os.open(output_dir, os.O_RDONLY)
    try:
        fcntl.flock(lock_fd, fcntl.LOCK_EX)
        final_paths = tuple(output_dir / name for name in ("clinical.duckdb", "audit.csv", "summary.json"))
        existing_paths = [path for path in final_paths if path.exists()]
        if existing_paths:
            names = ", ".join(str(path) for path in existing_paths)
            raise FileExistsError(f"Refusing to overwrite existing output files: {names}")

        with tempfile.TemporaryDirectory(prefix=".clinical-build-", dir=output_dir) as staging_name:
            staging_dir = Path(staging_name)
            working_database = staging_dir / "clinical.duckdb"
            working_audit = staging_dir / "audit.csv"
            working_summary = staging_dir / "summary.json"
            published: list[Path] = []
            try:
                store = DuckDBStore(working_database)
                try:
                    store.build(data_dir)
                    raw_answer, shifted_answer = store.verify_date_shift_invariance()
                    if raw_answer != shifted_answer:
                        raise RuntimeError("Date shifting changed the research answer.")

                    summary = store.summary(shifted_answer)
                    store.export_audit(working_audit)
                finally:
                    store.close()

                working_summary.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
                # Publish the summary last; its presence marks a completed artifact set.
                for staged, final in zip(
                    (working_database, working_audit, working_summary), final_paths
                ):
                    os.replace(staged, final)
                    published.append(final)
            except Exception:
                for path in published:
                    path.unlink(missing_ok=True)
                raise
    finally:
        fcntl.flock(lock_fd, fcntl.LOCK_UN)
        os.close(lock_fd)

    return summary


def count_aggregate(database: Path, kind: str, value: str, threshold: float | None = None) -> int:
    """Run one privacy-thresholded aggregate query against a completed database."""
    database = database.expanduser().resolve()
    if not (database.parent / "summary.json").is_file():
        raise FileNotFoundError(f"Output set is not marked complete: {database.parent}")
    with DuckDBStore(database, read_only=True) as store:
        return store.safe_count(kind, value, threshold)
