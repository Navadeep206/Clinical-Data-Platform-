"""Focused DuckDB ingestion for conditions."""

from __future__ import annotations

from typing import TYPE_CHECKING


if TYPE_CHECKING:
    from clinical_platform.infrastructure import DuckDBStore


class ConditionIngestor:
    def __init__(self, store: "DuckDBStore") -> None:
        self.store = store

    def build(self) -> None:
        self._build_conditions()

    def _build_conditions(self) -> None:
        self.store._child_stage("conditions", "START", with_stop=True)
        self.store.metrics["blank_condition_stop_dates"] = self.store.connection.execute(
            "SELECT count(*) FROM conditions_stage WHERE stop_source IS NULL"
        ).fetchone()[0]
        self.store._audit("conditions.csv", "stop_source IS NOT NULL AND stop_date IS NULL", "invalid_stop_date_nulled", "conditions_stage")
        self.store._audit("conditions.csv", "start_date IS NOT NULL AND stop_date < start_date", "condition_stop_before_start", "conditions_stage")
        self.store._audit_child_basics("conditions", "conditions.csv")
        self.store.connection.execute("""
            CREATE TEMP TABLE condition_ranked AS
            SELECT p.patient_id, s.code, s.start_date, s.stop_date, s.source_row,
                   row_number() OVER (
                     PARTITION BY p.patient_id, s.code, s.start_date, s.stop_date ORDER BY s.source_row
                   ) AS duplicate_rank
            FROM conditions_stage s JOIN patient_map p USING (source_id)
            WHERE s.code IS NOT NULL AND s.start_date IS NOT NULL
              AND (s.stop_date IS NULL OR s.stop_date >= s.start_date)
        """)
        self.store._audit("conditions.csv", "duplicate_rank > 1", "duplicate_condition", "condition_ranked")
        self.store.connection.execute("""
            CREATE TEMP TABLE valid_conditions AS
            SELECT patient_id, code, start_date, stop_date FROM condition_ranked WHERE duplicate_rank = 1
        """)
        self.store.connection.execute("""
            CREATE TABLE conditions AS
            SELECT v.patient_id, v.code, v.start_date + p.shift_days AS start_date,
                   v.stop_date + p.shift_days AS stop_date
            FROM valid_conditions v JOIN patient_map p USING (patient_id)
            ORDER BY v.code, v.patient_id
        """)
