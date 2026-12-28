"""Application use cases for pipeline runs and aggregate queries."""

from __future__ import annotations

import errno
import hashlib
import hmac
import json
import os
import secrets
import stat
import tempfile
import time
from pathlib import Path
from typing import BinaryIO

import duckdb

from clinical_platform.domain import PrivacySuppressed
from clinical_platform.infrastructure import FILES, DuckDBStore
from clinical_platform.query_history import QueryHistory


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
    if path.is_symlink():
        raise ValueError(f"Pseudonym key must not be a symbolic link: {path}")
    if len(key) < 32:
        raise ValueError(f"Pseudonym key must contain at least 32 bytes: {path}")
    if os.name != "nt":
        metadata = path.stat()
        if metadata.st_uid != os.geteuid():
            raise PermissionError(f"Pseudonym key must be owned by the current user: {path}")
        if stat.S_IMODE(metadata.st_mode) & 0o077:
            os.chmod(path, 0o600)
            if stat.S_IMODE(path.stat().st_mode) & 0o077:
                raise PermissionError(f"Pseudonym key must be owner-only: {path}")
    return key


def locate_audit_record(output_dir: Path, data_dir: Path, record_ref: str) -> tuple[str, int]:
    """Resolve an opaque audit reference locally without exporting source row numbers."""
    output_dir = output_dir.expanduser().resolve()
    data_dir = data_dir.expanduser().resolve()
    key_path = output_dir / ".clinical-platform.key"
    key = key_path.read_bytes()
    if len(key) < 32:
        raise ValueError(f"Pseudonym key must contain at least 32 bytes: {key_path}")
    if len(record_ref) != 64:
        raise ValueError("Audit reference must be a 64-character SHA-256 HMAC.")
    connection = duckdb.connect(":memory:")
    try:
        audit_path = output_dir / "audit.csv"
        if not audit_path.is_file():
            raise FileNotFoundError(f"Audit export not found: {audit_path}")
        audit_match = connection.execute(
            "SELECT source_file FROM read_csv_auto(?, header=true, all_varchar=true) "
            "WHERE record_ref = ? LIMIT 1",
            [str(audit_path), record_ref],
        ).fetchone()
        if audit_match is None:
            raise ValueError("Audit reference was not found in the supplied audit export.")
        source_file = audit_match[0]
        if source_file not in {f"{table}.csv" for table in FILES}:
            raise ValueError("Audit export contains an unsupported source file.")
        path = data_dir / source_file
        if not path.is_file():
            raise FileNotFoundError(f"Missing required input: {path}")
        rows = connection.execute(
            "SELECT ordinality FROM read_csv_auto(?, header=true, all_varchar=true) "
            "WITH ORDINALITY",
            [str(path)],
        )
        audit_hmac_base = hmac.new(key, b"audit:", hashlib.sha256)
        while batch := rows.fetchmany(8192):
            for (source_row,) in batch:
                token = f"{source_file}\0{source_row}".encode("utf-8")
                audit_hmac = audit_hmac_base.copy()
                audit_hmac.update(token)
                candidate = audit_hmac.hexdigest()
                if hmac.compare_digest(candidate, record_ref):
                    return source_file, source_row
    finally:
        connection.close()
    raise ValueError("Audit reference was not found in the supplied CSV files.")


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
                    raw_answer, shifted_answer = store.queries.verify_date_shift_invariance()
                    if raw_answer != shifted_answer:
                        raise RuntimeError("Date shifting changed the research answer.")

                    summary = store.queries.summary(shifted_answer)
                    store.queries.export_audit(working_audit)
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
    output_dir = database.parent
    if not (output_dir / "summary.json").is_file():
        raise FileNotFoundError(f"Output set is not marked complete: {output_dir}")
    lock_file = _acquire_output_lock(output_dir)
    try:
        key_path = output_dir / ".clinical-platform.key"
        if not key_path.is_file():
            raise FileNotFoundError(f"Private pseudonym key not found: {key_path}")
        key = _load_or_create_pseudonym_key(key_path)
        with DuckDBStore(database, read_only=True) as store:
            patient_ids = store.queries.matching_patient_ids(kind, value, threshold)
        if len(patient_ids) < 10:
            raise PrivacySuppressed("Count suppressed because it is below 10.")
        QueryHistory(
            output_dir / ".clinical-platform-query-history.sqlite", key
        ).record_or_reject(patient_ids)
        return len(patient_ids)
    finally:
        _release_output_lock(lock_file)
