"""Persistent local checks against pairwise small-group query differencing."""

from __future__ import annotations

import hashlib
import hmac
import os
import sqlite3
from pathlib import Path
from typing import Iterable

from clinical_platform.domain import PrivacySuppressed


class QueryHistory:
    """Store keyed patient tokens and reject queries with small set differences.

    The membership-row ceiling bounds on-disk growth. Once reached, new distinct
    cohorts fail closed so old query history is never discarded to make room.
    """

    def __init__(
        self,
        path: Path,
        key: bytes,
        threshold: int = 10,
        max_history_members: int = 2_000_000,
    ):
        if len(key) < 32:
            raise ValueError("Query-history key must contain at least 32 bytes.")
        if threshold < 2:
            raise ValueError("Query-history threshold must be at least 2.")
        if max_history_members < threshold:
            raise ValueError("Query-history storage limit must be at least the threshold.")
        self.path = path
        self.key = key
        self.threshold = threshold
        self.max_history_members = max_history_members

    def record_or_reject(self, patient_ids: Iterable[str]) -> None:
        tokens = sorted({
            hmac.new(
                self.key,
                b"query-member:" + patient_id.encode("utf-8"),
                hashlib.sha256,
            ).hexdigest()
            for patient_id in patient_ids
        })
        if len(tokens) < self.threshold:
            raise PrivacySuppressed(
                f"Count suppressed because it is below {self.threshold}."
            )

        # The application holds the output lock while calling this method.
        self._create_private_file()
        connection = sqlite3.connect(self.path, timeout=30)
        try:
            connection.execute("PRAGMA journal_mode=DELETE")
            connection.execute("""
                CREATE TABLE IF NOT EXISTS query_sets (
                    query_id TEXT PRIMARY KEY,
                    member_count INTEGER NOT NULL
                )
            """)
            connection.execute("""
                CREATE TABLE IF NOT EXISTS query_members (
                    query_id TEXT NOT NULL REFERENCES query_sets(query_id),
                    member_token TEXT NOT NULL,
                    PRIMARY KEY (query_id, member_token)
                )
            """)
            connection.execute("""
                CREATE INDEX IF NOT EXISTS query_members_token_idx
                ON query_members(member_token)
            """)
            connection.execute("CREATE TEMP TABLE candidate (member_token TEXT PRIMARY KEY)")
            connection.executemany(
                "INSERT INTO candidate VALUES (?)", ((token,) for token in tokens)
            )

            query_id = hashlib.sha256("".join(tokens).encode("ascii")).hexdigest()
            with connection:
                prior_queries = connection.execute(
                    "SELECT query_id, member_count FROM query_sets"
                ).fetchall()
                for prior_id, prior_count in prior_queries:
                    intersection = connection.execute("""
                        SELECT count(*)
                        FROM query_members saved JOIN candidate proposed USING (member_token)
                        WHERE saved.query_id = ?
                    """, [prior_id]).fetchone()[0]
                    proposed_only = len(tokens) - intersection
                    prior_only = prior_count - intersection
                    if (
                        0 < proposed_only < self.threshold
                        or 0 < prior_only < self.threshold
                    ):
                        raise PrivacySuppressed(
                            "Query suppressed because its overlap with a prior result "
                            f"would expose a group smaller than {self.threshold}."
                        )
                is_new_query = not any(
                    prior_id == query_id for prior_id, _ in prior_queries
                )
                if is_new_query:
                    saved_members = connection.execute(
                        "SELECT count(*) FROM query_members"
                    ).fetchone()[0]
                    if saved_members + len(tokens) > self.max_history_members:
                        raise PrivacySuppressed(
                            "Query suppressed because the protected query history has "
                            "reached its storage limit. Existing history was retained."
                        )
                    connection.execute(
                        "INSERT INTO query_sets VALUES (?, ?)",
                        [query_id, len(tokens)],
                    )
                    connection.executemany(
                        "INSERT INTO query_members VALUES (?, ?)",
                        ((query_id, token) for token in tokens),
                    )
        finally:
            connection.close()

    def _create_private_file(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if self.path.is_symlink():
            raise ValueError("Query-history database must not be a symbolic link.")
        try:
            descriptor = os.open(
                self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600
            )
        except FileExistsError:
            if self.path.is_symlink():
                raise ValueError("Query-history database must not be a symbolic link.")
            if os.name != "nt":
                if self.path.stat().st_uid != os.geteuid():
                    raise PermissionError(
                        "Query-history database must be owned by the current user."
                    )
                os.chmod(self.path, 0o600)
            return
        else:
            os.close(descriptor)
