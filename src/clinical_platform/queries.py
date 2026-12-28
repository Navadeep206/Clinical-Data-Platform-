"""Aggregate research queries and privacy-safe reports over a DuckDB connection."""

from __future__ import annotations

import csv
import hashlib
import heapq
import hmac
import math
import tempfile
from collections.abc import Iterator
from contextlib import ExitStack
from pathlib import Path
from typing import Any

from clinical_platform.domain import PrivacySuppressed


class DuckDBQueryService:
    def __init__(self, connection: Any, metrics: dict[str, int], audit_key: bytes | None):
        self.connection = connection
        self.metrics = metrics
        self._audit_key = audit_key

    def verify_date_shift_invariance(self) -> tuple[int, int]:
        result = self.connection.execute("""
            WITH raw_first_metformin AS (
                SELECT patient_id, min(start_date) AS first_date
                FROM valid_medications
                WHERE list_contains(string_split(lower(coalesce(drug_name, '')), ' / '), 'metformin')
                GROUP BY patient_id
            ), raw_cohort AS (
                SELECT f.patient_id
                FROM raw_first_metformin f JOIN patient_map p USING (patient_id)
                WHERE f.first_date >= p.birth_date + INTERVAL '18 years'
                  AND EXISTS (
                    SELECT 1 FROM valid_conditions c
                    WHERE c.patient_id = f.patient_id AND c.code = '44054006'
                  )
                  AND EXISTS (
                    SELECT 1 FROM valid_observations o
                    WHERE o.patient_id = f.patient_id AND o.code = '4548-4'
                      AND o.start_date > f.first_date
                      AND o.numeric_value > 5.7 AND o.unit = '%'
                  )
            ), shifted_first_metformin AS (
                SELECT patient_id, min(start_date) AS first_date
                FROM medications
                WHERE list_contains(string_split(lower(coalesce(drug_name, '')), ' / '), 'metformin')
                GROUP BY patient_id
            ), shifted_cohort AS (
                SELECT f.patient_id
                FROM shifted_first_metformin f JOIN patients p USING (patient_id)
                WHERE f.first_date >= p.birth_date + INTERVAL '18 years'
                  AND EXISTS (
                    SELECT 1 FROM conditions c
                    WHERE c.patient_id = f.patient_id AND c.code = '44054006'
                  )
                  AND EXISTS (
                    SELECT 1 FROM observations o
                    WHERE o.patient_id = f.patient_id AND o.code = '4548-4'
                      AND o.observation_date > f.first_date
                      AND o.numeric_value > 5.7 AND o.unit = '%'
                  )
            ), differences AS (
                SELECT r.patient_id AS raw_id, s.patient_id AS shifted_id
                FROM raw_cohort r FULL OUTER JOIN shifted_cohort s USING (patient_id)
                WHERE r.patient_id IS NULL OR s.patient_id IS NULL
            )
            SELECT (SELECT count(*) FROM raw_cohort),
                   (SELECT count(*) FROM shifted_cohort),
                   EXISTS (SELECT 1 FROM differences)
        """).fetchone()
        raw_count, shifted_count, has_differences = result
        if has_differences:
            raise RuntimeError("Date shifting changed cohort membership.")
        return raw_count, shifted_count

    def matching_patient_ids(
        self, kind: str, value: str, threshold: float | None = None
    ) -> tuple[str, ...]:
        return tuple(self.iter_matching_patient_ids(kind, value, threshold))

    def iter_matching_patient_ids(
        self, kind: str, value: str, threshold: float | None = None
    ) -> Iterator[str]:
        """Yield distinct matching IDs in stable order for bounded-memory callers."""
        value = value.strip()
        if not value:
            raise ValueError("--value must not be blank")
        if threshold is not None and not math.isfinite(threshold):
            raise ValueError("--greater-than must be finite")
        if threshold is not None and kind != "lab":
            raise ValueError("--greater-than is only valid for lab queries")
        if kind == "diagnosis":
            sql, params = "SELECT DISTINCT patient_id FROM conditions WHERE code = ?", [value]
        elif kind == "drug":
            sql = "SELECT DISTINCT patient_id FROM medications " \
                  "WHERE list_contains(string_split(lower(coalesce(drug_name, '')), ' / '), lower(?))"
            params = [value]
        elif kind == "lab":
            sql = "SELECT DISTINCT patient_id FROM observations WHERE code = ? AND numeric_value IS NOT NULL"
            params = [value]
            if threshold is not None:
                sql += " AND numeric_value > ?"
                params.append(threshold)
        else:
            raise ValueError("count kind must be diagnosis, lab, or drug")
        cursor = self.connection.execute(sql + " ORDER BY patient_id", params)
        while batch := cursor.fetchmany(8192):
            for (patient_id,) in batch:
                yield patient_id

    def safe_count(self, kind: str, value: str, threshold: float | None = None) -> int:
        count = len(self.matching_patient_ids(kind, value, threshold))
        if count < 10:
            raise PrivacySuppressed("Count suppressed because it is below 10.")
        return count

    def summary(self, answer: int) -> dict:
        audit = self.connection.execute(
            "SELECT reason, row_count FROM audit ORDER BY reason"
        ).fetchall()
        rows = {
            table: self.connection.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
            for table in ("patients", "conditions", "medications", "observations")
        }
        return {
            "accepted_rows": rows,
            "audit_rows_by_reason": {reason: count for reason, count in audit},
            "date_shift_invariance_verified": True,
            "research_answer": answer if answer >= 10 else None,
            "research_answer_suppressed": answer < 10,
            "source_rows": {
                name: self.metrics[f"{name}_source_rows"]
                for name in ("patients", "conditions", "medications", "observations")
            },
            "normalization_metrics": {
                key: value for key, value in self.metrics.items() if not key.endswith("_source_rows")
            },
        }

    def export_audit(self, path: Path) -> None:
        if self._audit_key is None:
            raise RuntimeError("Audit export requires the private pseudonym key.")
        events = self.connection.execute(
            "SELECT source_file, source_row, reason FROM audit_events"
        )
        audit_hmac_base = hmac.new(self._audit_key, b"audit:", hashlib.sha256)
        with tempfile.TemporaryDirectory(prefix=".audit-sort-", dir=path.parent) as temp_dir:
            run_paths = []
            run_number = 0
            while batch := events.fetchmany(8192):
                export_rows = []
                for source_file, source_row, reason in batch:
                    token = f"{source_file}\0{source_row}".encode("utf-8")
                    audit_hmac = audit_hmac_base.copy()
                    audit_hmac.update(token)
                    record_ref = audit_hmac.hexdigest()
                    export_rows.append((source_file, record_ref, reason))
                export_rows.sort()
                run_path = Path(temp_dir) / f"run-{run_number:05d}.csv"
                with run_path.open("w", newline="", encoding="utf-8") as stream:
                    csv.writer(stream).writerows(export_rows)
                run_paths.append(run_path)
                run_number += 1

            with path.open("w", newline="", encoding="utf-8") as output_stream:
                writer = csv.writer(output_stream)
                writer.writerow(("source_file", "record_ref", "reason"))
                with ExitStack() as stack:
                    iterators = []
                    for run_path in run_paths:
                        stream = stack.enter_context(
                            run_path.open(newline="", encoding="utf-8")
                        )
                        iterators.append(csv.reader(stream))
                    writer.writerows(heapq.merge(*iterators))
