"""Focused DuckDB ingestion for patients."""

from __future__ import annotations

from typing import TYPE_CHECKING

import hashlib
import hmac

from clinical_platform.domain import patient_shift_days
from clinical_platform.sql import date_expression as _date, text_expression as _text

if TYPE_CHECKING:
    from clinical_platform.infrastructure import DuckDBStore


class PatientIngestor:
    def __init__(self, store: "DuckDBStore") -> None:
        self.store = store

    def build(self) -> None:
        self._build_patients()

    def preserve_age_eligibility(self) -> None:
        self._preserve_age_eligibility_under_shift()

    def _build_patients(self) -> None:
        id_col = self.store._column("patients", "Id", "PATIENT")
        birth_col = self.store._column("patients", "BIRTHDATE", "BIRTH_DATE")
        death_col = self.store._column("patients", "DEATHDATE", "DEATH_DATE")
        self.store.connection.execute(f"""
            CREATE TEMP TABLE patient_stage AS
            SELECT source_row, {_text('r', id_col)} AS source_id,
                   {_date('r', birth_col)} AS birth_date,
                   {_date('r', death_col)} AS death_date,
                   {_text('r', death_col)} AS death_source
            FROM raw_patients r
        """)
        self.store.metrics["blank_patient_death_dates"] = self.store.connection.execute(
            "SELECT count(*) FROM patient_stage WHERE death_source IS NULL"
        ).fetchone()[0]
        self.store._audit("patients.csv", "source_id IS NULL", "missing_patient_id", "patient_stage")
        self.store._audit("patients.csv", "source_id IS NOT NULL AND birth_date IS NULL", "missing_or_invalid_birth_date", "patient_stage")
        self.store._audit("patients.csv", "death_source IS NOT NULL AND death_date IS NULL", "invalid_death_date_nulled", "patient_stage")
        self.store._audit("patients.csv", "birth_date IS NOT NULL AND death_date < birth_date", "death_before_birth_nulled", "patient_stage")
        self.store.connection.execute("""
            CREATE TEMP TABLE patient_ranked AS
            SELECT *, row_number() OVER (PARTITION BY source_id ORDER BY source_row) AS duplicate_rank
            FROM patient_stage
            WHERE source_id IS NOT NULL AND birth_date IS NOT NULL
        """)
        self.store._audit("patients.csv", "duplicate_rank > 1", "duplicate_patient_id", "patient_ranked")
        self.store.connection.execute("""
            CREATE TABLE patient_base AS
            SELECT source_id, birth_date,
                   CASE WHEN death_date >= birth_date THEN death_date END AS death_date
            FROM patient_ranked WHERE duplicate_rank = 1
        """)
        self.store.connection.execute("""
            CREATE TEMP TABLE patient_map (
                source_id VARCHAR, patient_id VARCHAR, birth_date DATE,
                death_date DATE, shift_days INTEGER
            )
        """)
        rows = self.store.connection.cursor()
        rows.execute(
            "SELECT source_id, birth_date, death_date FROM patient_base ORDER BY source_id"
        )
        patient_hmac_base = hmac.new(
            self.store._pseudonym_key, b"patient:", hashlib.sha256
        )
        while batch := rows.fetchmany(8192):
            patient_records = []
            for source_id, birth, death in batch:
                patient_hmac = patient_hmac_base.copy()
                patient_hmac.update(source_id.encode("utf-8"))
                patient_id = "P" + patient_hmac.hexdigest()
                patient_records.append(
                    (source_id, patient_id, birth, death, patient_shift_days(patient_id))
                )
            self.store.connection.executemany(
                "INSERT INTO patient_map VALUES (?, ?, ?, ?, ?)",
                patient_records,
            )
        rows.close()
        self.store.connection.execute("DROP TABLE patient_base")

    def _preserve_age_eligibility_under_shift(self) -> None:
        self.store.connection.execute("""
            CREATE TEMP TABLE age_eligibility_mismatches AS
            WITH first_metformin AS (
                SELECT patient_id, min(start_date) AS first_date
                FROM valid_medications
                WHERE list_contains(string_split(lower(coalesce(drug_name, '')), ' / '), 'metformin')
                GROUP BY patient_id
            ), patient_age AS (
                SELECT p.patient_id, p.birth_date, f.first_date,
                       f.first_date >= p.birth_date + INTERVAL '18 years' AS age_eligible
                FROM patient_map p JOIN first_metformin f USING (patient_id)
            )
            SELECT a.patient_id
            FROM patient_age a JOIN patient_map p USING (patient_id)
            WHERE a.age_eligible <> (
                a.first_date + p.shift_days >= a.birth_date + p.shift_days + INTERVAL '18 years'
            )
        """)
        self.store.connection.execute("""
            CREATE TEMP TABLE fallback_patient_shifts AS
            WITH first_metformin AS (
                SELECT patient_id, min(start_date) AS first_date
                FROM valid_medications
                WHERE list_contains(string_split(lower(coalesce(drug_name, '')), ' / '), 'metformin')
                GROUP BY patient_id
            ), patient_age AS (
                SELECT p.patient_id, p.birth_date, f.first_date,
                       f.first_date >= p.birth_date + INTERVAL '18 years' AS age_eligible
                FROM patient_map p JOIN first_metformin f USING (patient_id)
                JOIN age_eligibility_mismatches m USING (patient_id)
            ), candidates AS (
                SELECT CAST(range AS INTEGER) AS shift_days
                FROM range(-365, 366) WHERE range <> 0
            ), safe_candidates AS (
                SELECT a.patient_id, c.shift_days
                FROM patient_age a CROSS JOIN candidates c
                WHERE (a.first_date + c.shift_days >=
                       a.birth_date + c.shift_days + INTERVAL '18 years') = a.age_eligible
            ), ranked AS (
                SELECT patient_id, shift_days,
                       row_number() OVER (
                           PARTITION BY patient_id ORDER BY hash(patient_id, shift_days), shift_days
                       ) AS preference
                FROM safe_candidates
            )
            SELECT patient_id, shift_days FROM ranked WHERE preference = 1
        """)
        missing = self.store.connection.execute("""
            SELECT count(*) FROM age_eligibility_mismatches m
            LEFT JOIN fallback_patient_shifts s USING (patient_id)
            WHERE s.patient_id IS NULL
        """).fetchone()[0]
        if missing:
            raise RuntimeError("Could not find a date shift that preserves age eligibility.")
        self.store.connection.execute("""
            UPDATE patient_map AS p SET shift_days = s.shift_days
            FROM fallback_patient_shifts AS s WHERE p.patient_id = s.patient_id
        """)
