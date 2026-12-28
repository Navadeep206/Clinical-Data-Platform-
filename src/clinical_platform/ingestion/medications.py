"""Focused DuckDB ingestion for medications."""

from __future__ import annotations

import csv
import re
from pathlib import Path
from typing import TYPE_CHECKING

from clinical_platform.medication_terms import normalize_drug_name

if TYPE_CHECKING:
    from clinical_platform.infrastructure import DuckDBStore


class MedicationIngestor:
    def __init__(self, store: "DuckDBStore", aliases: dict[str, str] | None = None) -> None:
        self.store = store
        self.aliases = aliases or {}

    @staticmethod
    def load_aliases(data_dir: Path) -> dict[str, str]:
        path = data_dir / "medication_aliases.csv"
        if not path.exists():
            return {}
        with path.open(newline="", encoding="utf-8-sig") as stream:
            reader = csv.DictReader(stream)
            required = {
                "source_label",
                "ingredient_names",
                "terminology_source",
                "terminology_version",
            }
            if not required.issubset(reader.fieldnames or ()):
                raise ValueError(
                    "medication_aliases.csv requires source_label, ingredient_names, "
                    "terminology_source, and terminology_version columns."
                )
            aliases = {}
            for row in reader:
                source_label = (row.get("source_label") or "").strip().casefold()
                ingredient_names = re.sub(
                    r"\s*/\s*", " / ", (row.get("ingredient_names") or "").strip().casefold()
                )
                source = (row.get("terminology_source") or "").strip()
                version = (row.get("terminology_version") or "").strip()
                if not source_label or not ingredient_names or not source or not version:
                    raise ValueError(
                        f"medication_aliases.csv contains an incomplete row: {path}"
                    )
                if source_label in aliases and aliases[source_label] != ingredient_names:
                    raise ValueError(
                        f"Conflicting medication aliases for {source_label!r}: {path}"
                    )
                aliases[source_label] = ingredient_names
        return aliases

    def build(self) -> None:
        self._build_medications()

    def persist(self) -> None:
        self._persist_medications()

    def _persist_medications(self) -> None:
        self.store.connection.execute("""
            CREATE TABLE medications AS
            SELECT v.patient_id, v.code, v.drug_name,
                   v.start_date + p.shift_days AS start_date,
                   v.stop_date + p.shift_days AS stop_date
            FROM valid_medications v JOIN patient_map p USING (patient_id)
            ORDER BY v.drug_name, v.patient_id
        """)

    def _build_medications(self) -> None:
        self.store._child_stage("medications", "START", with_stop=True)
        self.store.metrics["blank_medication_stop_dates"] = self.store.connection.execute(
            "SELECT count(*) FROM medications_stage WHERE stop_source IS NULL"
        ).fetchone()[0]
        self.store._audit(
            "medications.csv",
            "stop_source IS NOT NULL AND stop_date IS NULL",
            "invalid_stop_date_nulled",
            "medications_stage",
        )
        self.store._audit(
            "medications.csv",
            "start_date IS NOT NULL AND stop_date < start_date",
            "medication_stop_before_start",
            "medications_stage",
        )
        self.store._audit_child_basics("medications", "medications.csv")
        descriptions = self.store.connection.execute(
            "SELECT DISTINCT description FROM medications_stage WHERE description IS NOT NULL"
        ).fetchall()
        self.store.connection.execute(
            "CREATE TEMP TABLE medication_name_alias "
            "(source_description VARCHAR, drug_name VARCHAR)"
        )
        self.store.connection.executemany(
            "INSERT INTO medication_name_alias VALUES (?, ?)",
            [
                (description, normalize_drug_name(description, self.aliases))
                for (description,) in descriptions
            ],
        )
        self.store.connection.execute("""
            CREATE TEMP TABLE medication_clean AS
            SELECT p.patient_id, s.code, s.start_date, s.stop_date,
                   d.drug_name,
                   s.source_row
            FROM medications_stage s JOIN patient_map p USING (source_id)
            LEFT JOIN medication_name_alias d ON s.description = d.source_description
            WHERE s.code IS NOT NULL AND s.start_date IS NOT NULL
              AND (s.stop_date IS NULL OR s.stop_date >= s.start_date)
        """)
        self.store.connection.execute("""
            CREATE TEMP TABLE medication_ranked AS
            SELECT *, row_number() OVER (
                PARTITION BY patient_id, code, start_date, stop_date, drug_name ORDER BY source_row
            ) AS duplicate_rank FROM medication_clean
        """)
        self.store._audit("medications.csv", "duplicate_rank > 1", "duplicate_medication", "medication_ranked")
        self.store.connection.execute("""
            CREATE TEMP TABLE valid_medications AS
            SELECT patient_id, code, start_date, stop_date, drug_name
            FROM medication_ranked WHERE duplicate_rank = 1
        """)
