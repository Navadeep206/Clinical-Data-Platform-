"""Focused DuckDB ingestion for observations."""

from __future__ import annotations

from typing import TYPE_CHECKING

from clinical_platform.domain import HBA1C_CODE, HBA1C_UNIT, UNIT_CONVERSION, normalize_unit
from clinical_platform.sql import literal as _literal

if TYPE_CHECKING:
    from clinical_platform.infrastructure import DuckDBStore


class ObservationIngestor:
    def __init__(self, store: "DuckDBStore") -> None:
        self.store = store

    def build(self) -> None:
        self._build_observations()

    def _build_observations(self) -> None:
        self.store._child_stage("observations", "DATE")
        self.store.connection.execute("""
            INSERT INTO audit
            SELECT 'observations.csv', source_row,
                   CASE
                     WHEN source_id IS NULL THEN 'missing_patient_reference'
                     WHEN source_id NOT IN (SELECT source_id FROM patient_map) THEN 'unknown_patient'
                     WHEN code IS NULL THEN 'missing_code'
                     ELSE 'missing_or_invalid_date'
                   END
            FROM observations_stage
            WHERE source_id IS NULL
               OR source_id NOT IN (SELECT source_id FROM patient_map)
               OR code IS NULL OR start_date IS NULL
        """)
        conversion_code, source_unit, target_unit, factor = UNIT_CONVERSION
        self.store.connection.execute("""
            CREATE TEMP TABLE observation_value_issues AS
            SELECT source_row,
                   CASE value_status
                     WHEN 'missing' THEN 'missing_observation_value'
                     WHEN 'non_numeric' THEN 'non_numeric_value_redacted'
                     ELSE 'non_finite_numeric_value'
                   END AS reason,
                   source_id IS NOT NULL
                     AND source_id IN (SELECT source_id FROM patient_map)
                     AND code IS NOT NULL AND start_date IS NOT NULL AS countable
            FROM observations_stage
            WHERE value_status <> 'numeric'
        """)
        self.store.connection.execute("""
            INSERT INTO audit
            SELECT 'observations.csv', source_row, reason
            FROM observation_value_issues
        """)
        self.store.metrics["non_numeric_observation_rows_excluded"] = self.store.connection.execute(
            "SELECT count(*) FROM observation_value_issues WHERE countable"
        ).fetchone()[0]
        raw_units = self.store.connection.execute(
            "SELECT DISTINCT unit FROM observations_stage WHERE unit IS NOT NULL"
        ).fetchall()
        self.store.connection.execute("CREATE TEMP TABLE unit_alias (source_unit VARCHAR, normalized_unit VARCHAR)")
        self.store.connection.executemany(
            "INSERT INTO unit_alias VALUES (?, ?)",
            [(unit, normalize_unit(unit)) for (unit,) in raw_units],
        )
        self.store.connection.execute("""
            CREATE TEMP TABLE observations_normalized AS
            SELECT s.source_row, s.source_id, s.code, s.start_date, s.value_text,
                   s.numeric_value, s.unit AS source_unit, a.normalized_unit AS unit
            FROM observations_stage s LEFT JOIN unit_alias a ON s.unit = a.source_unit
        """)
        self.store.connection.execute(f"""
            CREATE TEMP TABLE unit_frequencies AS
            WITH unit_observations AS (
                SELECT DISTINCT s.source_id, s.code, s.start_date, s.value_text,
                                s.numeric_value, s.unit
                FROM observations_normalized s JOIN patient_map p USING (source_id)
                WHERE s.code IS NOT NULL AND s.unit IS NOT NULL AND s.start_date IS NOT NULL
                  AND s.numeric_value IS NOT NULL
            )
            SELECT code, unit, count(*) AS frequency
            FROM unit_observations
            GROUP BY code, unit
        """)
        self.store.connection.execute(f"""
            CREATE TEMP TABLE ambiguous_unit_codes AS
            SELECT code FROM (
                SELECT code, rank() OVER (PARTITION BY code ORDER BY frequency DESC) AS frequency_rank
                FROM unit_frequencies
            ) ranked
            WHERE frequency_rank = 1
              AND code NOT IN ({_literal(conversion_code)}, {_literal(HBA1C_CODE)})
            GROUP BY code HAVING count(*) > 1
        """)
        self.store.connection.execute(f"""
            CREATE TEMP TABLE observation_units AS
            WITH ranked_units AS (
                SELECT code, unit, frequency,
                       rank() OVER (PARTITION BY code ORDER BY frequency DESC) AS frequency_rank
                FROM unit_frequencies
            ), canonical_units AS (
                SELECT code,
                       CASE
                         WHEN code = {_literal(conversion_code)} THEN {_literal(target_unit)}
                         WHEN code = {_literal(HBA1C_CODE)} THEN {_literal(HBA1C_UNIT)}
                         ELSE unit
                       END AS unit
                FROM ranked_units WHERE frequency_rank = 1
                  AND code NOT IN (SELECT code FROM ambiguous_unit_codes)
                UNION ALL
                SELECT {_literal(HBA1C_CODE)}, {_literal(HBA1C_UNIT)}
                WHERE NOT EXISTS (SELECT 1 FROM ranked_units WHERE code = {_literal(HBA1C_CODE)})
            )
            SELECT DISTINCT code, unit FROM canonical_units
        """)
        self.store.connection.execute(f"""
            INSERT INTO audit
            SELECT 'observations.csv', s.source_row,
                   CASE
                     WHEN s.code = {_literal(conversion_code)}
                          AND s.unit = {_literal(source_unit)}
                          AND s.numeric_value IS NOT NULL
                          AND NOT isfinite(s.numeric_value * {factor})
                       THEN 'unit_conversion_overflow'
                     WHEN a.code IS NOT NULL
                          AND s.start_date IS NOT NULL
                          AND s.numeric_value IS NOT NULL AND s.unit IS NOT NULL
                       THEN 'ambiguous_canonical_unit'
                     WHEN s.code IS NOT NULL AND s.start_date IS NOT NULL
                          AND s.numeric_value IS NOT NULL AND s.unit IS NOT NULL
                          AND u.unit IS NOT NULL AND s.unit <> u.unit
                          AND NOT (s.code = {_literal(conversion_code)}
                                   AND s.unit = {_literal(source_unit)}
                                   AND u.unit = {_literal(target_unit)})
                       THEN 'inconsistent_unit'
                     WHEN s.code IS NOT NULL AND s.start_date IS NOT NULL
                          AND s.numeric_value IS NOT NULL
                          AND s.unit IS NULL AND u.unit IS NULL
                       THEN 'numeric_value_missing_unit'
                   END
            FROM observations_normalized s LEFT JOIN observation_units u USING (code)
            LEFT JOIN ambiguous_unit_codes a USING (code)
            WHERE (s.code = {_literal(conversion_code)}
                   AND s.unit = {_literal(source_unit)}
                   AND s.numeric_value IS NOT NULL
                   AND NOT isfinite(s.numeric_value * {factor}))
               OR (a.code IS NOT NULL AND s.start_date IS NOT NULL
                   AND s.numeric_value IS NOT NULL AND s.unit IS NOT NULL)
               OR (s.code IS NOT NULL AND s.start_date IS NOT NULL
                   AND s.numeric_value IS NOT NULL AND s.unit IS NOT NULL
                   AND u.unit IS NOT NULL AND s.unit <> u.unit
                   AND NOT (s.code = {_literal(conversion_code)}
                            AND s.unit = {_literal(source_unit)}
                            AND u.unit = {_literal(target_unit)}))
               OR (s.code IS NOT NULL AND s.start_date IS NOT NULL
                   AND s.numeric_value IS NOT NULL
                   AND s.unit IS NULL AND u.unit IS NULL)
        """)
        self.store.connection.execute(f"""
            CREATE TEMP TABLE observation_ranked AS
            SELECT p.patient_id, s.code, s.start_date,
                   CASE WHEN s.code = {_literal(conversion_code)} AND s.unit = {_literal(source_unit)} AND u.unit = {_literal(target_unit)} AND s.numeric_value IS NOT NULL AND isfinite(s.numeric_value * {factor})
                        THEN CAST(s.numeric_value * {factor} AS VARCHAR) ELSE s.value_text END AS value_text,
                   CASE WHEN s.code = {_literal(conversion_code)} AND s.unit = {_literal(source_unit)} AND u.unit = {_literal(target_unit)} AND s.numeric_value IS NOT NULL AND isfinite(s.numeric_value * {factor})
                        THEN s.numeric_value * {factor} ELSE s.numeric_value END AS numeric_value,
                   coalesce(u.unit, s.unit) AS unit, s.unit AS source_unit, s.source_row,
                   row_number() OVER (
                     PARTITION BY p.patient_id, s.code, s.start_date,
                                  CASE WHEN s.code = {_literal(conversion_code)} AND s.unit = {_literal(source_unit)} AND u.unit = {_literal(target_unit)} AND s.numeric_value IS NOT NULL AND isfinite(s.numeric_value * {factor})
                                       THEN CAST(s.numeric_value * {factor} AS VARCHAR) ELSE s.value_text END,
                                  coalesce(u.unit, s.unit) ORDER BY s.source_row
                   ) AS duplicate_rank
            FROM observations_normalized s
            JOIN patient_map p USING (source_id)
            LEFT JOIN observation_units u USING (code)
            WHERE s.code IS NOT NULL AND s.start_date IS NOT NULL
              AND (s.unit = u.unit OR (s.unit IS NULL AND (u.unit IS NOT NULL OR s.numeric_value IS NULL))
                   OR (s.code = {_literal(conversion_code)} AND s.unit = {_literal(source_unit)} AND u.unit = {_literal(target_unit)}
                       AND s.numeric_value IS NOT NULL AND isfinite(s.numeric_value * {factor})))
              AND s.numeric_value IS NOT NULL
        """)
        self.store._audit("observations.csv", "duplicate_rank > 1", "duplicate_observation", "observation_ranked")
        self.store.connection.execute("""
            CREATE TEMP VIEW valid_observations AS
            SELECT patient_id, code, start_date, value_text, numeric_value, unit
            FROM observation_ranked WHERE duplicate_rank = 1
        """)
        self.store.connection.execute("""
            CREATE TABLE observations AS
            SELECT v.patient_id, v.code, v.value_text, v.numeric_value, v.unit,
                   v.start_date + p.shift_days AS observation_date
            FROM valid_observations v JOIN patient_map p USING (patient_id)
            ORDER BY v.code, v.patient_id
        """)
        self.store.metrics["observation_rows_with_imputed_unit"] = self.store.connection.execute("""
            SELECT count(*) FROM observation_ranked
            WHERE duplicate_rank = 1 AND source_unit IS NULL AND unit IS NOT NULL
        """).fetchone()[0]
        self.store.metrics["normalized_metformin_rows"] = self.store.connection.execute(
            "SELECT count(*) FROM valid_medications "
            "WHERE list_contains(string_split(lower(coalesce(drug_name, '')), ' / '), 'metformin')"
        ).fetchone()[0]
        self.store.metrics["medications_missing_description"] = self.store.connection.execute(
            "SELECT count(*) FROM medications_stage WHERE description IS NULL"
        ).fetchone()[0]
