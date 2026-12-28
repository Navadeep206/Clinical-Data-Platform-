"""Patient-level differential privacy for interactive distinct-patient counts."""

from __future__ import annotations

import hashlib
import hmac
import math
import os
import secrets
import sqlite3
from pathlib import Path
from typing import Iterable


TOTAL_EPSILON = 1.0
QUERY_EPSILON = 0.1
SUPPRESSION_THRESHOLD = 10


class PrivacyBudgetExhausted(RuntimeError):
    """Raised when another distinct count would exceed the configured budget."""


class PrivacyLedger:
    """Memoize noisy count releases and account for sequential composition.

    Counts have patient-level add/remove sensitivity one. Each new cohort spends
    ``QUERY_EPSILON``; repeated queries for the exact same patient set return the
    previously stored post-processed result and spend no additional budget.
    """

    def __init__(
        self,
        path: Path,
        key: bytes,
        total_epsilon: float = TOTAL_EPSILON,
        query_epsilon: float = QUERY_EPSILON,
        threshold: int = SUPPRESSION_THRESHOLD,
    ):
        if len(key) < 32:
            raise ValueError("Privacy-ledger key must contain at least 32 bytes.")
        if not math.isfinite(total_epsilon) or total_epsilon <= 0:
            raise ValueError("Total epsilon must be a finite positive number.")
        if not math.isfinite(query_epsilon) or query_epsilon <= 0:
            raise ValueError("Query epsilon must be a finite positive number.")
        if query_epsilon > total_epsilon:
            raise ValueError("Query epsilon cannot exceed the total privacy budget.")
        if threshold < 1:
            raise ValueError("Suppression threshold must be positive.")
        self.path = path
        self.key = key
        self.total_epsilon = total_epsilon
        self.query_epsilon = query_epsilon
        self.threshold = threshold

    def release(self, patient_ids: Iterable[str]) -> int | None:
        """Release a count from unique IDs supplied in deterministic order."""
        query_fingerprint = hmac.new(
            self.key,
            b"query-cohort:",
            hashlib.sha256,
        )
        member_count = 0
        for patient_id in patient_ids:
            token = hmac.new(
                self.key,
                b"query-member:" + patient_id.encode("utf-8"),
                hashlib.sha256,
            ).hexdigest()
            query_fingerprint.update(token.encode("ascii"))
            member_count += 1
        query_id = query_fingerprint.hexdigest()

        self._create_private_file()
        connection = sqlite3.connect(self.path, timeout=30)
        try:
            connection.execute("PRAGMA journal_mode=DELETE")
            connection.execute("""
                CREATE TABLE IF NOT EXISTS privacy_budget (
                    singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
                    epsilon_spent REAL NOT NULL
                )
            """)
            connection.execute("""
                CREATE TABLE IF NOT EXISTS releases (
                    query_id TEXT PRIMARY KEY,
                    response_count INTEGER,
                    suppressed INTEGER NOT NULL,
                    epsilon REAL NOT NULL
                )
            """)
            with connection:
                connection.execute(
                    "INSERT OR IGNORE INTO privacy_budget VALUES (1, 0.0)"
                )
                prior = connection.execute(
                    "SELECT response_count, suppressed FROM releases WHERE query_id = ?",
                    [query_id],
                ).fetchone()
                if prior is not None:
                    response_count, suppressed = prior
                    return None if suppressed else int(response_count)

                spent = connection.execute(
                    "SELECT epsilon_spent FROM privacy_budget WHERE singleton = 1"
                ).fetchone()[0]
                if spent + self.query_epsilon > self.total_epsilon + 1e-12:
                    raise PrivacyBudgetExhausted(
                        "Differential-privacy budget exhausted; no new count was released."
                    )

                noisy_count = max(
                    0,
                    math.floor(
                        member_count + _sample_laplace(1.0 / self.query_epsilon) + 0.5
                    ),
                )
                suppressed = noisy_count < self.threshold
                response_count = None if suppressed else noisy_count
                connection.execute(
                    "UPDATE privacy_budget SET epsilon_spent = ? WHERE singleton = 1",
                    [spent + self.query_epsilon],
                )
                connection.execute(
                    "INSERT INTO releases VALUES (?, ?, ?, ?)",
                    [query_id, response_count, int(suppressed), self.query_epsilon],
                )
                return response_count
        finally:
            connection.close()

    def _create_private_file(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if self.path.is_symlink():
            raise ValueError("Privacy-ledger database must not be a symbolic link.")
        try:
            descriptor = os.open(
                self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600
            )
        except FileExistsError:
            if self.path.is_symlink():
                raise ValueError("Privacy-ledger database must not be a symbolic link.")
            if os.name != "nt":
                if self.path.stat().st_uid != os.geteuid():
                    raise PermissionError(
                        "Privacy-ledger database must be owned by the current user."
                    )
                os.chmod(self.path, 0o600)
            return
        else:
            os.close(descriptor)


def _sample_laplace(scale: float) -> float:
    """Draw Laplace(0, scale) noise from the operating system CSPRNG."""
    centered = secrets.SystemRandom().random() - 0.5
    direction = 1.0 if centered >= 0 else -1.0
    return -scale * direction * math.log1p(-2.0 * abs(centered))
