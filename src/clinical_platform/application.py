"""Application use cases for pipeline runs and aggregate queries."""

from __future__ import annotations

import errno
import json
import os
import secrets
import tempfile
import time
from pathlib import Path
from typing import BinaryIO

from clinical_platform.infrastructure import DuckDBStore


def _acquire_output_lock(output_dir: Path) -> BinaryIO:
    lock_file = (output_dir / ".clinical-platform.lock").open("a+b")
    lock_file.seek(0, os.SEEK_END)
    if lock_file.tell() == 0:
        lock_file.write(b"\0")
        lock_file.flush()

    lock_file.seek(0)
    try:
        if os.name == "nt":
            import msvcrt

            while True:
                try:
                    msvcrt.locking(lock_file.fileno(), msvcrt.LK_NBLCK, 1)
                    break
                except OSError as error:
                    if error.errno not in (errno.EACCES, errno.EDEADLK):
                        raise
                    time.sleep(0.1)
        else:
            import fcntl

            fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX)
    except Exception:
        lock_file.close()
        raise
    return lock_file


def _release_output_lock(lock_file: BinaryIO) -> None:
    try:
        lock_file.seek(0)
        if os.name == "nt":
            import msvcrt

            msvcrt.locking(lock_file.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)
    finally:
        lock_file.close()


def _load_or_create_pseudonym_key(path: Path) -> bytes:
    """Keep one private HMAC key beside this output set for reproducible IDs."""
    try:
        key = path.read_bytes()
    except FileNotFoundError:
        key = secrets.token_bytes(32)
        try:
            descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            key = path.read_bytes()
        else:
            with os.fdopen(descriptor, "wb") as stream:
                stream.write(key)
                stream.flush()
                os.fsync(stream.fileno())
    if len(key) < 32:
        raise ValueError(f"Pseudonym key must contain at least 32 bytes: {path}")
    return key


def run_pipeline(data_dir: Path, output_dir: Path) -> dict:
    data_dir = data_dir.expanduser().resolve()
    output_dir = output_dir.expanduser().resolve()
    output_dir.mkdir(parents=True, exist_ok=True)

    lock_file = _acquire_output_lock(output_dir)
    try:
        final_paths = tuple(output_dir / name for name in ("clinical.duckdb", "audit.csv", "summary.json"))
        existing_paths = [path for path in final_paths if path.exists()]
        if existing_paths:
            names = ", ".join(str(path) for path in existing_paths)
            raise FileExistsError(f"Refusing to overwrite existing output files: {names}")
        pseudonym_key = _load_or_create_pseudonym_key(output_dir / ".clinical-platform.key")

        with tempfile.TemporaryDirectory(prefix=".clinical-build-", dir=output_dir) as staging_name:
            staging_dir = Path(staging_name)
            working_database = staging_dir / "clinical.duckdb"
            working_audit = staging_dir / "audit.csv"
            working_summary = staging_dir / "summary.json"
            published: list[Path] = []
            try:
                store = DuckDBStore(working_database, pseudonym_key=pseudonym_key)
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
        _release_output_lock(lock_file)

    return summary


def count_aggregate(database: Path, kind: str, value: str, threshold: float | None = None) -> int:
    """Run one privacy-thresholded aggregate query against a completed database."""
    database = database.expanduser().resolve()
    if not (database.parent / "summary.json").is_file():
        raise FileNotFoundError(f"Output set is not marked complete: {database.parent}")
    with DuckDBStore(database, read_only=True) as store:
        return store.safe_count(kind, value, threshold)
