"""DuckDB adapter for fast, set-based ingestion and aggregate queries."""

from __future__ import annotations

import csv
import hashlib
import hmac
import math
from pathlib import Path

import duckdb

from clinical_platform.domain import (
    HBA1C_CODE,
    HBA1C_UNIT,
    UNIT_CONVERSION,
    PrivacySuppressed,
    normalize_drug_name,
    normalize_unit,
    patient_shift_days,
)


FILES = ("patients", "conditions", "medications", "observations")


def _ident(value: str) -> str:
    return '"' + value.replace('"', '""') + '"'


def _literal(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def _text(alias: str, column: str) -> str:
    return f"NULLIF(TRIM({alias}.{_ident(column)}), '')"


def _date(alias: str, column: str) -> str:
    value = _text(alias, column)
    return f"COALESCE(TRY_CAST({value} AS DATE), TRY_CAST({value} AS TIMESTAMP)::DATE)"


class DuckDBStore:
    def __init__(self, path: Path, read_only: bool = False, pseudonym_key: bytes | None = None):
        if read_only and not path.is_file():
            raise FileNotFoundError(f"Database not found: {path}")
        self.connection = duckdb.connect(str(path), read_only=read_only)
        if not read_only:
            self.connection.execute("CREATE TABLE audit (source_file VARCHAR, source_row BIGINT, reason VARCHAR)")
        self.metrics: dict[str, int] = {}
        if not read_only and (pseudonym_key is None or len(pseudonym_key) < 32):
            raise ValueError("A pseudonym key of at least 32 bytes is required for ingestion.")
        self._pseudonym_key = pseudonym_key

    def __enter__(self) -> "DuckDBStore":
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def close(self) -> None:
        self.connection.close()

    def _raw_table(self, name: str, data_dir: Path) -> None:
        path = data_dir / f"{name}.csv"
        if not path.is_file():
            raise FileNotFoundError(f"Missing required input: {path}")
        self.connection.execute(
            f"CREATE TEMP TABLE raw_{name} AS "
            "SELECT ordinality AS source_row, * EXCLUDE (ordinality) "
            "FROM read_csv_auto(?, header=true, all_varchar=true) WITH ORDINALITY",
            [str(path)],
        )
        self.metrics[f"{name}_source_rows"] = self.connection.execute(
            f"SELECT count(*) FROM raw_{name}"
        ).fetchone()[0]

    def _column(self, table: str, *candidates: str) -> str:
        columns = {row[0].casefold(): row[0] for row in self.connection.execute(
            f"SELECT * FROM raw_{table} LIMIT 0"
        ).description}
        for candidate in candidates:
            if candidate.casefold() in columns:
                return columns[candidate.casefold()]
        raise ValueError(f"{table}.csv is missing a required column: {' / '.join(candidates)}")

    def _audit(self, file: str, condition: str, reason: str, table: str) -> None:
        self.connection.execute(
            f"INSERT INTO audit SELECT ?, source_row, ? FROM {table} WHERE {condition}",
            [file, reason],
        )

    def build(self, data_dir: Path) -> None:
        for name in FILES:
            self._raw_table(name, data_dir)
        self._build_patients()
        self._build_medications()
        self._preserve_age_eligibility_under_shift()
        self.connection.execute("""
            CREATE TABLE patients AS
            SELECT patient_id, birth_date + shift_days AS birth_date,
                   death_date + shift_days AS death_date
            FROM patient_map
        """)
        self._build_conditions()
        self._persist_medications()
        self._build_observations()
        self.connection.execute("CREATE TEMP TABLE audit_events AS SELECT source_file, source_row, reason FROM audit")
        self.connection.execute("CREATE TEMP TABLE audit_counts AS SELECT reason, count(*) AS row_count FROM audit GROUP BY reason")
        self.connection.execute("DROP TABLE audit")
        self.connection.execute("CREATE TABLE audit AS SELECT reason, row_count FROM audit_counts")

    def _build_patients(self) -> None:
        id_col = self._column("patients", "Id", "PATIENT")
        birth_col = self._column("patients", "BIRTHDATE", "BIRTH_DATE")
        death_col = self._column("patients", "DEATHDATE", "DEATH_DATE")
        self.connection.execute(f"""
            CREATE TEMP TABLE patient_stage AS
            SELECT source_row, {_text('r', id_col)} AS source_id,
                   {_date('r', birth_col)} AS birth_date,
                   {_date('r', death_col)} AS death_date,
                   {_text('r', death_col)} AS death_source
            FROM raw_patients r
        """)
        self.metrics["blank_patient_death_dates"] = self.connection.execute(
            "SELECT count(*) FROM patient_stage WHERE death_source IS NULL"
        ).fetchone()[0]
        self._audit("patients.csv", "source_id IS NULL", "missing_patient_id", "patient_stage")
        self._audit("patients.csv", "source_id IS NOT NULL AND birth_date IS NULL", "missing_or_invalid_birth_date", "patient_stage")
        self._audit("patients.csv", "death_source IS NOT NULL AND death_date IS NULL", "invalid_death_date_nulled", "patient_stage")
        self._audit("patients.csv", "birth_date IS NOT NULL AND death_date < birth_date", "death_before_birth_nulled", "patient_stage")
        self.connection.execute("""
            CREATE TEMP TABLE patient_ranked AS
            SELECT *, row_number() OVER (PARTITION BY source_id ORDER BY source_row) AS duplicate_rank
            FROM patient_stage
            WHERE source_id IS NOT NULL AND birth_date IS NOT NULL
        """)
        self._audit("patients.csv", "duplicate_rank > 1", "duplicate_patient_id", "patient_ranked")
        self.connection.execute("""
            CREATE TEMP TABLE patient_base AS
            SELECT source_id, birth_date,
                   CASE WHEN death_date >= birth_date THEN death_date END AS death_date
            FROM patient_ranked WHERE duplicate_rank = 1
        """)
        self.connection.execute("""
            CREATE TEMP TABLE patient_map (
                source_id VARCHAR, patient_id VARCHAR, birth_date DATE,
                death_date DATE, shift_days INTEGER
            )
        """)
        rows = self.connection.execute(
            "SELECT source_id, birth_date, death_date FROM patient_base"
        ).fetchall()
        patient_records = []
        for source_id, birth, death in rows:
            patient_id = "P" + hmac.new(
                self._pseudonym_key, b"patient:" + source_id.encode("utf-8"), hashlib.sha256
            ).hexdigest()
            patient_records.append(
                (source_id, patient_id, birth, death, patient_shift_days(patient_id))
            )
        self.connection.executemany(
            "INSERT INTO patient_map VALUES (?, ?, ?, ?, ?)",
            patient_records,
        )

    def _preserve_age_eligibility_under_shift(self) -> None:
        self.connection.execute("""
            CREATE TEMP TABLE safe_patient_shifts AS
            WITH first_metformin AS (
                SELECT patient_id, min(start_date) AS first_date
                FROM valid_medications
                WHERE lower(coalesce(drug_name, '')) = 'metformin'
                GROUP BY patient_id
            ), patient_age AS (
                SELECT p.patient_id, p.birth_date, f.first_date,
                       f.first_date >= p.birth_date + INTERVAL '18 years' AS age_eligible
                FROM patient_map p JOIN first_metformin f USING (patient_id)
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
        missing = self.connection.execute("""
            SELECT count(*) FROM (
                SELECT patient_id FROM valid_medications
                WHERE lower(coalesce(drug_name, '')) = 'metformin'
                GROUP BY patient_id
            ) m LEFT JOIN safe_patient_shifts s USING (patient_id)
            WHERE s.patient_id IS NULL
        """).fetchone()[0]
        if missing:
            raise RuntimeError("Could not find a date shift that preserves age eligibility.")
        self.connection.execute("""
            UPDATE patient_map AS p SET shift_days = s.shift_days
            FROM safe_patient_shifts AS s WHERE p.patient_id = s.patient_id
        """)

    def _child_stage(self, table: str, date_column: str, with_stop: bool = False) -> None:
        patient_col = self._column(table, "PATIENT", "Id")
        code_col = self._column(table, "CODE", "LOINC", "RxNorm")
        value_col = self._column(table, "DESCRIPTION", "VALUE") if table != "observations" else self._column(table, "VALUE")
        date_col = self._column(table, date_column)
        stop_expr = "NULL::DATE"
        stop_source_expr = "NULL::VARCHAR"
        if with_stop:
            stop_col = self._column(table, "STOP", "END")
            stop_expr = _date("r", stop_col)
            stop_source_expr = _text("r", stop_col)
        if table == "observations":
            unit_col = self._column(table, "UNITS", "UNIT")
            unit_expr = _text("r", unit_col)
            description_expr = "NULL::VARCHAR"
        else:
            unit_expr = "NULL::VARCHAR"
            description_expr = _text("r", value_col) if table == "medications" else "NULL::VARCHAR"
        source_value_expr = _text("r", value_col) if table == "observations" else "NULL::VARCHAR"
        numeric_expr = f"TRY_CAST({source_value_expr} AS DOUBLE)"
        safe_value_expr = f"CASE WHEN isfinite({numeric_expr}) THEN CAST({numeric_expr} AS VARCHAR) END"
        finite_numeric_expr = f"CASE WHEN isfinite({numeric_expr}) THEN {numeric_expr} END"
        self.connection.execute(f"""
            CREATE TEMP TABLE {table}_stage AS
            SELECT source_row, {_text('r', patient_col)} AS source_id,
                   {_text('r', code_col)} AS code,
                   {_date('r', date_col)} AS start_date,
                   {stop_expr} AS stop_date,
                   {stop_source_expr} AS stop_source,
                   {description_expr} AS description,
                   {unit_expr} AS unit,
                   {source_value_expr} AS source_value,
                   {safe_value_expr if table == 'observations' else 'NULL::VARCHAR'} AS value_text,
                   {finite_numeric_expr if table == 'observations' else 'NULL::DOUBLE'} AS numeric_value
            FROM raw_{table} r
        """)

    def _audit_child_basics(self, table: str, source_file: str, require_date: bool = True) -> None:
        self._audit(source_file, "source_id IS NULL", "missing_patient_reference", f"{table}_stage")
        self._audit(source_file, "source_id IS NOT NULL AND source_id NOT IN (SELECT source_id FROM patient_map)", "unknown_patient", f"{table}_stage")
        self._audit(source_file, "code IS NULL", "missing_code", f"{table}_stage")
        if require_date:
            self._audit(source_file, "start_date IS NULL", "missing_or_invalid_date", f"{table}_stage")

    def _build_conditions(self) -> None:
        self._child_stage("conditions", "START", with_stop=True)
        self.metrics["blank_condition_stop_dates"] = self.connection.execute(
            "SELECT count(*) FROM conditions_stage WHERE stop_source IS NULL"
        ).fetchone()[0]
        self._audit("conditions.csv", "stop_source IS NOT NULL AND stop_date IS NULL", "invalid_stop_date_nulled", "conditions_stage")
        self._audit("conditions.csv", "start_date IS NOT NULL AND stop_date < start_date", "condition_stop_before_start", "conditions_stage")
        self._audit_child_basics("conditions", "conditions.csv")
        self.connection.execute("""
            CREATE TEMP TABLE condition_ranked AS
            SELECT p.patient_id, s.code, s.start_date, s.stop_date, s.source_row,
                   row_number() OVER (
                     PARTITION BY p.patient_id, s.code, s.start_date, s.stop_date ORDER BY s.source_row
                   ) AS duplicate_rank
            FROM conditions_stage s JOIN patient_map p USING (source_id)
            WHERE s.code IS NOT NULL AND s.start_date IS NOT NULL
              AND (s.stop_date IS NULL OR s.stop_date >= s.start_date)
        """)
        self._audit("conditions.csv", "duplicate_rank > 1", "duplicate_condition", "condition_ranked")
        self.connection.execute("""
            CREATE TEMP TABLE valid_conditions AS
            SELECT patient_id, code, start_date, stop_date FROM condition_ranked WHERE duplicate_rank = 1
        """)
        self.connection.execute("""
            CREATE TABLE conditions AS
            SELECT v.patient_id, v.code, v.start_date + p.shift_days AS start_date,
                   v.stop_date + p.shift_days AS stop_date
            FROM valid_conditions v JOIN patient_map p USING (patient_id)
        """)

    def _persist_medications(self) -> None:
        self.connection.execute("""
            CREATE TABLE medications AS
            SELECT v.patient_id, v.code, v.drug_name,
                   v.start_date + p.shift_days AS start_date,
                   v.stop_date + p.shift_days AS stop_date
            FROM valid_medications v JOIN patient_map p USING (patient_id)
        """)

    def _build_medications(self) -> None:
        self._child_stage("medications", "START", with_stop=True)
        self.metrics["blank_medication_stop_dates"] = self.connection.execute(
            "SELECT count(*) FROM medications_stage WHERE stop_source IS NULL"
        ).fetchone()[0]
        self._audit("medications.csv", "stop_source IS NOT NULL AND stop_date IS NULL", "invalid_stop_date_nulled", "medications_stage")
        self._audit("medications.csv", "start_date IS NOT NULL AND stop_date < start_date", "medication_stop_before_start", "medications_stage")
        self._audit_child_basics("medications", "medications.csv")
        descriptions = self.connection.execute(
            "SELECT DISTINCT description FROM medications_stage WHERE description IS NOT NULL"
        ).fetchall()
        self.connection.execute(
            "CREATE TEMP TABLE medication_name_alias "
            "(source_description VARCHAR, drug_name VARCHAR)"
        )
        self.connection.executemany(
            "INSERT INTO medication_name_alias VALUES (?, ?)",
            [(description, normalize_drug_name(description)) for (description,) in descriptions],
        )
        self.connection.execute("""
            CREATE TEMP TABLE medication_clean AS
            SELECT p.patient_id, s.code, s.start_date, s.stop_date,
                   d.drug_name,
                   s.source_row
            FROM medications_stage s JOIN patient_map p USING (source_id)
            LEFT JOIN medication_name_alias d ON s.description = d.source_description
            WHERE s.code IS NOT NULL AND s.start_date IS NOT NULL
              AND (s.stop_date IS NULL OR s.stop_date >= s.start_date)
        """)
        self.connection.execute("""
            CREATE TEMP TABLE medication_ranked AS
            SELECT *, row_number() OVER (
                PARTITION BY patient_id, code, start_date, stop_date, drug_name ORDER BY source_row
            ) AS duplicate_rank FROM medication_clean
        """)
        self._audit("medications.csv", "duplicate_rank > 1", "duplicate_medication", "medication_ranked")
        self.connection.execute("""
            CREATE TEMP TABLE valid_medications AS
            SELECT patient_id, code, start_date, stop_date, drug_name
            FROM medication_ranked WHERE duplicate_rank = 1
        """)

    def _build_observations(self) -> None:
        self._child_stage("observations", "DATE")
        self._audit_child_basics("observations", "observations.csv")
        conversion_code, source_unit, target_unit, factor = UNIT_CONVERSION
        self.metrics["observations_without_numeric_value"] = self.connection.execute(
            "SELECT count(*) FROM observations_stage WHERE value_text IS NULL"
        ).fetchone()[0]
        self._audit(
            "observations.csv",
            "source_value IS NOT NULL AND TRY_CAST(source_value AS DOUBLE) IS NULL",
            "non_numeric_value_redacted",
            "observations_stage",
        )
        self._audit(
            "observations.csv",
            "source_value IS NOT NULL AND TRY_CAST(source_value AS DOUBLE) IS NOT NULL AND NOT isfinite(TRY_CAST(source_value AS DOUBLE))",
            "non_finite_numeric_value",
            "observations_stage",
        )
        raw_units = self.connection.execute(
            "SELECT DISTINCT unit FROM observations_stage WHERE unit IS NOT NULL"
        ).fetchall()
        self.connection.execute("CREATE TEMP TABLE unit_alias (source_unit VARCHAR, normalized_unit VARCHAR)")
        self.connection.executemany(
            "INSERT INTO unit_alias VALUES (?, ?)",
            [(unit, normalize_unit(unit)) for (unit,) in raw_units],
        )
        self.connection.execute("""
            CREATE TEMP VIEW observations_normalized AS
            SELECT s.source_row, s.source_id, s.code, s.start_date, s.value_text,
                   s.numeric_value, s.unit AS source_unit, a.normalized_unit AS unit
            FROM observations_stage s LEFT JOIN unit_alias a ON s.unit = a.source_unit
        """)
        self.connection.execute(f"""
            INSERT INTO audit
            SELECT 'observations.csv', source_row, 'unit_conversion_overflow'
            FROM observations_normalized
            WHERE code = {_literal(conversion_code)} AND unit = {_literal(source_unit)}
              AND numeric_value IS NOT NULL AND NOT isfinite(numeric_value * {factor})
        """)
        self.connection.execute(f"""
            CREATE TEMP TABLE observation_units AS
            WITH unit_observations AS (
                SELECT DISTINCT s.source_id, s.code, s.start_date, s.value_text,
                                s.numeric_value, s.unit
                FROM observations_normalized s JOIN patient_map p USING (source_id)
                WHERE s.code IS NOT NULL AND s.unit IS NOT NULL AND s.start_date IS NOT NULL
            ), ranked_units AS (
                SELECT code, unit, count(*) AS frequency,
                       row_number() OVER (PARTITION BY code ORDER BY count(*) DESC, unit) AS rank
                FROM unit_observations
                GROUP BY code, unit
            ), canonical_units AS (
                SELECT code,
                       CASE
                         WHEN code = {_literal(conversion_code)} THEN {_literal(target_unit)}
                         WHEN code = {_literal(HBA1C_CODE)} THEN {_literal(HBA1C_UNIT)}
                         ELSE unit
                       END AS unit
                FROM ranked_units WHERE rank = 1
                UNION ALL
                SELECT {_literal(HBA1C_CODE)}, {_literal(HBA1C_UNIT)}
                WHERE NOT EXISTS (SELECT 1 FROM ranked_units WHERE code = {_literal(HBA1C_CODE)})
            )
            SELECT DISTINCT code, unit FROM canonical_units
        """)
        self.connection.execute(f"""
            INSERT INTO audit
            SELECT 'observations.csv', s.source_row, 'inconsistent_unit'
            FROM observations_normalized s LEFT JOIN observation_units u USING (code)
            WHERE s.code IS NOT NULL AND s.start_date IS NOT NULL
              AND s.unit IS NOT NULL AND (u.unit IS NULL OR s.unit <> u.unit)
              AND NOT (s.code = {_literal(conversion_code)} AND s.unit = {_literal(source_unit)} AND u.unit = {_literal(target_unit)})
        """)
        self.connection.execute("""
            INSERT INTO audit
            SELECT 'observations.csv', s.source_row, 'numeric_value_missing_unit'
            FROM observations_normalized s LEFT JOIN observation_units u USING (code)
            WHERE s.code IS NOT NULL AND s.start_date IS NOT NULL
              AND s.numeric_value IS NOT NULL AND s.unit IS NULL AND u.unit IS NULL
        """)
        self.connection.execute(f"""
            CREATE TEMP TABLE observation_ranked AS
            SELECT p.patient_id, s.code, s.start_date,
                   CASE WHEN s.code = {_literal(conversion_code)} AND s.unit = {_literal(source_unit)} AND u.unit = {_literal(target_unit)} AND s.numeric_value IS NOT NULL AND isfinite(s.numeric_value * {factor})
                        THEN CAST(s.numeric_value * {factor} AS VARCHAR) ELSE s.value_text END AS value_text,
                   CASE WHEN s.code = {_literal(conversion_code)} AND s.unit = {_literal(source_unit)} AND u.unit = {_literal(target_unit)} AND s.numeric_value IS NOT NULL AND isfinite(s.numeric_value * {factor})
                        THEN s.numeric_value * {factor} ELSE s.numeric_value END AS numeric_value,
                   coalesce(u.unit, s.unit) AS unit, s.source_row,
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
        """)
        self._audit("observations.csv", "duplicate_rank > 1", "duplicate_observation", "observation_ranked")
        self.connection.execute("""
            CREATE TEMP VIEW valid_observations AS
            SELECT patient_id, code, start_date, value_text, numeric_value, unit
            FROM observation_ranked WHERE duplicate_rank = 1
        """)
        self.connection.execute("""
            CREATE TABLE observations AS
            SELECT v.patient_id, v.code, v.value_text, v.numeric_value, v.unit,
                   v.start_date + p.shift_days AS observation_date
            FROM valid_observations v JOIN patient_map p USING (patient_id)
        """)
        self.metrics["observation_rows_with_imputed_unit"] = self.connection.execute("""
            SELECT count(*) FROM observations_normalized s JOIN observation_units u USING (code)
            JOIN patient_map p USING (source_id)
            WHERE s.source_unit IS NULL AND s.start_date IS NOT NULL AND s.code IS NOT NULL
        """).fetchone()[0]
        self.metrics["normalized_metformin_rows"] = self.connection.execute(
            "SELECT count(*) FROM valid_medications WHERE drug_name = 'metformin'"
        ).fetchone()[0]
        self.metrics["medications_missing_description"] = self.connection.execute(
            "SELECT count(*) FROM medications_stage WHERE description IS NULL"
        ).fetchone()[0]

    def _research_patient_ids(self, shifted: bool) -> set[str]:
        if shifted:
            patients, conditions, medications, observations = "patients", "conditions", "medications", "observations"
            obs_date = "o.observation_date"
        else:
            patients, conditions, medications, observations = "patient_map", "valid_conditions", "valid_medications", "valid_observations"
            obs_date = "o.start_date"
        rows = self.connection.execute(f"""
            WITH first_metformin AS (
                SELECT patient_id, min(start_date) AS first_date
                FROM {medications}
                WHERE lower(coalesce(drug_name, '')) = 'metformin'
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
                  AND o.{obs_date.split('.')[-1]} > e.first_date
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
        if threshold is not None and not math.isfinite(threshold):
            raise ValueError("--greater-than must be finite")
        if threshold is not None and kind != "lab":
            raise ValueError("--greater-than is only valid for lab queries")
        if kind == "diagnosis":
            sql, params = "SELECT count(DISTINCT patient_id) FROM conditions WHERE code = ?", [value]
        elif kind == "drug":
            sql, params = "SELECT count(DISTINCT patient_id) FROM medications WHERE lower(drug_name) = lower(?)", [value]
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
            "source_rows": {name: self.metrics[f"{name}_source_rows"] for name in FILES},
            "normalization_metrics": {
                key: value for key, value in self.metrics.items() if not key.endswith("_source_rows")
            },
        }

    def export_audit(self, path: Path) -> None:
        events = self.connection.execute(
            "SELECT source_file, source_row, reason FROM audit_events "
            "ORDER BY source_file, source_row, reason"
        ).fetchall()
        with path.open("w", newline="", encoding="utf-8") as stream:
            writer = csv.writer(stream)
            writer.writerow(("source_file", "record_ref", "reason"))
            for source_file, source_row, reason in events:
                token = f"{source_file}\0{source_row}".encode("utf-8")
                record_ref = hmac.new(
                    self._pseudonym_key, b"audit:" + token, hashlib.sha256
                ).hexdigest()
                writer.writerow((source_file, record_ref, reason))
