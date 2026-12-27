"""Aggregate research queries and privacy-safe reports over a DuckDB connection."""

from __future__ import annotations

import csv
import hashlib
import hmac
import math
from pathlib import Path
from typing import Any

from clinical_platform.domain import PrivacySuppressed


class DuckDBQueryService:
    def __init__(self, connection: Any, metrics: dict[str, int], audit_key: bytes | None):
        self.connection = connection
        self.metrics = metrics
        self._audit_key = audit_key

    def _research_patient_ids(self, shifted: bool) -> set[str]:
        if shifted:
            patients, conditions, medications, observations = (
                "patients", "conditions", "medications", "observations"
            )
            obs_date = "o.observation_date"
        else:
            patients, conditions, medications, observations = (
                "patient_map", "valid_conditions", "valid_medications", "valid_observations"
            )
            obs_date = "o.start_date"
        rows = self.connection.execute(f"""
            WITH first_metformin AS (
                SELECT patient_id, min(start_date) AS first_date
                FROM {medications}
                WHERE list_contains(string_split(lower(coalesce(drug_name, '')), ' / '), 'metformin')
                GROUP BY patient_id
            ), eligible AS (
                SELECT f.patient_id, f.first_date
                FROM first_metformin f JOIN {patients} p USING (patient_id)
                WHERE f.first_date >= p.birth_date + INTERVAL '18 years'
                  AND EXISTS (
                    SELECT 1 FROM {conditions} c
                    WHERE c.patient_id = f.patient_id AND c.code = '44054006'
                  )
            )
            SELECT DISTINCT e.patient_id
            FROM eligible e
            WHERE EXISTS (
                SELECT 1 FROM {observations} o
                WHERE o.patient_id = e.patient_id AND o.code = '4548-4'
                  AND {obs_date} > e.first_date
                  AND o.numeric_value > 5.7 AND o.unit = '%'
            )
        """).fetchall()
        return {row[0] for row in rows}

    def verify_date_shift_invariance(self) -> tuple[int, int]:
        raw_patients = self._research_patient_ids(False)
        shifted_patients = self._research_patient_ids(True)
        if raw_patients != shifted_patients:
            raise RuntimeError("Date shifting changed cohort membership.")
        return len(raw_patients), len(shifted_patients)

    def safe_count(self, kind: str, value: str, threshold: float | None = None) -> int:
        value = value.strip()
        if not value:
            raise ValueError("--value must not be blank")
        if threshold is not None and not math.isfinite(threshold):
            raise ValueError("--greater-than must be finite")
        if threshold is not None and kind != "lab":
            raise ValueError("--greater-than is only valid for lab queries")
        if kind == "diagnosis":
            sql, params = "SELECT count(DISTINCT patient_id) FROM conditions WHERE code = ?", [value]
        elif kind == "drug":
            sql = "SELECT count(DISTINCT patient_id) FROM medications " \
                  "WHERE list_contains(string_split(lower(coalesce(drug_name, '')), ' / '), lower(?))"
            params = [value]
        elif kind == "lab":
            sql = "SELECT count(DISTINCT patient_id) FROM observations WHERE code = ? AND numeric_value IS NOT NULL"
            params = [value]
            if threshold is not None:
                sql += " AND numeric_value > ?"
                params.append(threshold)
        else:
            raise ValueError("count kind must be diagnosis, lab, or drug")
        count = self.connection.execute(sql, params).fetchone()[0]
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
        ).fetchall()
        export_rows = []
        for source_file, source_row, reason in events:
            token = f"{source_file}\0{source_row}".encode("utf-8")
            record_ref = hmac.new(
                self._audit_key, b"audit:" + token, hashlib.sha256
            ).hexdigest()
            export_rows.append((source_file, record_ref, reason))
        export_rows.sort()
        with path.open("w", newline="", encoding="utf-8") as stream:
            writer = csv.writer(stream)
            writer.writerow(("source_file", "record_ref", "reason"))
            writer.writerows(export_rows)
