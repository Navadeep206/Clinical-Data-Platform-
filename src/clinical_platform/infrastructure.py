"""DuckDB adapter for fast, set-based ingestion and aggregate queries."""

from __future__ import annotations

from pathlib import Path

import duckdb

from clinical_platform.sql import date_expression, text_expression
from clinical_platform.ingestion.conditions import ConditionIngestor
from clinical_platform.ingestion.medications import MedicationIngestor
from clinical_platform.ingestion.observations import ObservationIngestor
from clinical_platform.ingestion.patients import PatientIngestor
from clinical_platform.queries import DuckDBQueryService


FILES = ("patients", "conditions", "medications", "observations")


class DuckDBStore:
    def __init__(self, path: Path, read_only: bool = False, pseudonym_key: bytes | None = None):
        if read_only and not path.is_file():
            raise FileNotFoundError(f"Database not found: {path}")
        self.connection = duckdb.connect(str(path), read_only=read_only)
        if not read_only:
            self.connection.execute(
                "CREATE TABLE audit (source_file VARCHAR, source_row BIGINT, reason VARCHAR)"
            )
        self.metrics: dict[str, int] = {}
        if not read_only and (pseudonym_key is None or len(pseudonym_key) < 32):
            raise ValueError("A pseudonym key of at least 32 bytes is required for ingestion.")
        self._pseudonym_key = pseudonym_key
        self.queries = DuckDBQueryService(self.connection, self.metrics, pseudonym_key)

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
        patient_ingestor = PatientIngestor(self)
        patient_ingestor.build()
        medication_ingestor = MedicationIngestor(
            self, MedicationIngestor.load_aliases(data_dir)
        )
        medication_ingestor.build()
        patient_ingestor.preserve_age_eligibility()
        self.connection.execute("""
            CREATE TABLE patients AS
            SELECT patient_id, birth_date + shift_days AS birth_date,
                   death_date + shift_days AS death_date
            FROM patient_map
        """)
        ConditionIngestor(self).build()
        medication_ingestor.persist()
        ObservationIngestor(self).build()
        # The contract is one audit outcome per source row. Several checks may
        # flag a malformed row, so keep the most actionable reason once.
        self.connection.execute("""
            CREATE TEMP TABLE audit_events AS
            SELECT source_file, source_row, reason FROM (
                SELECT source_file, source_row, reason,
                       row_number() OVER (
                           PARTITION BY source_file, source_row
                           ORDER BY CASE reason
                               WHEN 'missing_patient_id' THEN 1
                               WHEN 'missing_patient_reference' THEN 1
                               WHEN 'unknown_patient' THEN 2
                               WHEN 'missing_or_invalid_birth_date' THEN 3
                               WHEN 'missing_or_invalid_date' THEN 3
                               WHEN 'missing_code' THEN 4
                               WHEN 'condition_stop_before_start' THEN 5
                               WHEN 'medication_stop_before_start' THEN 5
                               WHEN 'inconsistent_unit' THEN 6
                               WHEN 'ambiguous_canonical_unit' THEN 6
                               WHEN 'numeric_value_missing_unit' THEN 7
                               WHEN 'missing_observation_value' THEN 8
                               WHEN 'non_finite_numeric_value' THEN 8
                               WHEN 'non_numeric_value_redacted' THEN 8
                               WHEN 'unit_conversion_overflow' THEN 9
                               WHEN 'duplicate_patient_id' THEN 10
                               WHEN 'duplicate_condition' THEN 10
                               WHEN 'duplicate_medication' THEN 10
                               WHEN 'duplicate_observation' THEN 10
                               ELSE 20
                           END, reason
                       ) AS audit_rank
                FROM audit
            ) ranked WHERE audit_rank = 1
        """)
        self.connection.execute("""
            CREATE TEMP TABLE audit_counts AS
            SELECT reason, count(*) AS row_count FROM audit_events GROUP BY reason
        """)
        self.connection.execute("DROP TABLE audit")
        self.connection.execute("CREATE TABLE audit AS SELECT reason, row_count FROM audit_counts")
    def _child_stage(self, table: str, date_column: str, with_stop: bool = False) -> None:
        patient_col = self._column(table, "PATIENT", "Id")
        code_col = self._column(table, "CODE", "LOINC", "RxNorm")
        value_col = (
            self._column(table, "VALUE")
            if table == "observations"
            else self._column(table, "DESCRIPTION", "VALUE")
        )
        date_col = self._column(table, date_column)
        stage_columns = [
            "source_row",
            f"{text_expression('r', patient_col)} AS source_id",
            f"{text_expression('r', code_col)} AS code",
            f"{date_expression('r', date_col)} AS start_date",
        ]
        if with_stop:
            stop_col = self._column(table, "STOP", "END")
            stage_columns.extend((
                f"{date_expression('r', stop_col)} AS stop_date",
                f"{text_expression('r', stop_col)} AS stop_source",
            ))
        if table == "observations":
            unit_col = self._column(table, "UNITS", "UNIT")
            source_value_expr = text_expression("r", value_col)
            numeric_expr = f"TRY_CAST({source_value_expr} AS DOUBLE)"
            stage_columns.extend((
                f"{text_expression('r', unit_col)} AS unit",
                f"{source_value_expr} AS source_value",
                f"CASE WHEN isfinite({numeric_expr}) "
                f"THEN CAST({numeric_expr} AS VARCHAR) END AS value_text",
                f"CASE WHEN isfinite({numeric_expr}) THEN {numeric_expr} END AS numeric_value",
                f"CASE WHEN {source_value_expr} IS NULL THEN 'missing' "
                f"WHEN {numeric_expr} IS NULL THEN 'non_numeric' "
                f"WHEN NOT isfinite({numeric_expr}) THEN 'non_finite' "
                f"ELSE 'numeric' END AS value_status",
            ))
        elif table == "medications":
            stage_columns.append(f"{text_expression('r', value_col)} AS description")
        self.connection.execute(f"""
            CREATE TEMP TABLE {table}_stage AS
            SELECT {', '.join(stage_columns)}
            FROM raw_{table} r
        """)

    def _audit_child_basics(self, table: str, source_file: str) -> None:
        self._audit(
            source_file, "source_id IS NULL", "missing_patient_reference", f"{table}_stage"
        )
        self._audit(
            source_file,
            "source_id IS NOT NULL AND source_id NOT IN (SELECT source_id FROM patient_map)",
            "unknown_patient",
            f"{table}_stage",
        )
        self._audit(source_file, "code IS NULL", "missing_code", f"{table}_stage")
        self._audit(
            source_file, "start_date IS NULL", "missing_or_invalid_date", f"{table}_stage"
        )
