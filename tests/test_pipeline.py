from __future__ import annotations

import csv
import os
import stat
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import duckdb

from clinical_platform.application import (
    _load_or_create_pseudonym_key,
    count_aggregate,
    locate_audit_record,
    run_pipeline,
)
from clinical_platform.domain import PrivacySuppressed
from clinical_platform.infrastructure import DuckDBStore
from clinical_platform.ingestion.medications import MedicationIngestor
from clinical_platform.medication_terms import normalize_drug_name
from clinical_platform.privacy_ledger import PrivacyBudgetExhausted, PrivacyLedger
from clinical_platform.queries import DuckDBQueryService
from scripts.verify_research_answer import independent_answer


def _write_csv(path: Path, header: list[str], rows: list[list[str]]) -> None:
    with path.open("w", newline="", encoding="utf-8") as stream:
        writer = csv.writer(stream)
        writer.writerow(header)
        writer.writerows(rows)


def _fixture(folder: Path) -> None:
    patients = []
    conditions = []
    medications = []
    observations = []
    for index in range(12):
        patient_id = f"synthetic-{index}"
        birth_date = (
            "2005-01-01" if index == 10 else
            "2000-02-29" if index == 11 else
            "1990-01-01"
        )
        death_date = "1980-01-01" if index == 0 else ""
        patients.append([patient_id, birth_date, death_date, f"Test Person {index}", "Sample Street"])
        condition_date = "2018-02-01" if index == 11 else "2020-01-01"
        medication_date = "2018-02-28" if index == 11 else "2020-01-10T22:00:00-08:00"
        observation_date = "2018-03-01" if index == 11 else "2020-01-20T01:00:00Z"
        conditions.append([condition_date, "", patient_id, "44054006", "Diabetes"])
        medications.append([medication_date, "", patient_id, "rx-1", "24 HR Metformin hydrochloride 500 MG Extended Release Oral Tablet"])
        medications.append([medication_date, "", patient_id, "rx-combination", "Glyburide 5 MG / Metformin 500 MG Oral Tablet"])
        observations.append([observation_date, patient_id, "4548-4", "HbA1c", "6.1", "%"])

    conditions.append(["2020-01-01", "", "unknown-patient", "44054006", "Diabetes"])
    conditions.append(["not-a-date", "", "unknown-patient", "", "Malformed row"])
    conditions.append(["2020-01-01", "", "synthetic-0", "44054006", "Diabetes"])
    conditions.append(["2020-02-01", "2020-01-31", "synthetic-0", "bad-condition-interval", "Bad interval"])
    medications.append(["not-a-date", "", "synthetic-0", "rx-1", "Metformin 500 mg Tablet"])
    medications.append(["2020-02-01", "2020-01-31", "synthetic-0", "bad-medication-interval", "Other drug"])
    medications.append(["2020-01-11", "", "synthetic-0", "rx-decoy", "Not metformin supplement"])
    observations.append(["2020-02-01", "synthetic-0", "4548-4", "HbA1c", "8.0", "mg/dL"])
    observations.append(["2020-02-01", "synthetic-0", "unitless-test", "Test", "2.0", ""])
    observations.append(["2020-02-02", "synthetic-0", "10834-0", "Extreme", "1e308", "g/dL"])
    observations.extend([
        ["2020-04-01", "synthetic-0", "text-result", "Qualitative", "Positive", "text"],
        ["2020-04-01", "synthetic-0", "text-result", "Qualitative", "Negative", "text"],
        ["2020-04-02", "synthetic-0", "10834-0", "Bad qualitative", "not numeric", "g/dL"],
        ["2020-04-03", "synthetic-0", "unit-text-vote", "Text-only", "Positive", "alpha-unit"],
        ["2020-04-04", "synthetic-0", "unit-text-vote", "Numeric", "2", "zeta-unit"],
        ["2020-04-05", "synthetic-0", "blank-value", "Missing", "", "unit"],
        ["2020-04-06", "synthetic-0", "unit-tie", "Tie A", "1", "alpha-unit"],
        ["2020-04-07", "synthetic-1", "unit-tie", "Tie B", "2", "zeta-unit"],
    ])
    observations.append(["2020-03-01", "synthetic-0", "unit-skew", "Test", "1", "alpha-unit"])
    observations.extend([
        ["2020-03-01", "synthetic-1", "unit-skew", "Test", "2", "zeta-unit"],
        ["2020-03-02", "synthetic-1", "unit-skew", "Test", "3", "zeta-unit"],
        ["2020-03-02", "synthetic-1", "unit-skew", "Test", "3", "zeta-unit"],
        ["2020-03-03", "synthetic-1", "unit-skew", "Test", "4", ""],
        ["2020-03-03", "synthetic-1", "unit-skew", "Test", "4", ""],
    ])
    for index in range(9):
        conditions.append(["2021-01-01", "", f"synthetic-{index}", "SMALL-GROUP", "Small cohort"])

    _write_csv(folder / "patients.csv", ["Id", "BIRTHDATE", "DEATHDATE", "FIRST", "ADDRESS"], patients)
    _write_csv(folder / "conditions.csv", ["START", "STOP", "PATIENT", "CODE", "DESCRIPTION"], conditions)
    _write_csv(folder / "medications.csv", ["START", "STOP", "PATIENT", "CODE", "DESCRIPTION"], medications)
    _write_csv(folder / "observations.csv", ["DATE", "PATIENT", "CODE", "DESCRIPTION", "VALUE", "UNITS"], observations)


class DomainTests(unittest.TestCase):
    def test_drug_name_normalization(self) -> None:
        examples = {
            "24 HR Metformin hydrochloride 500 MG Extended Release Oral Tablet": "metformin",
            "Levora 0.15/30 28 Day Pack": "levonorgestrel / ethinyl estradiol",
            "insulin human isophane 70 UNT/ML / Regular Insulin Human 30 UNT/ML Injectable Suspension [Humulin]":
                "insulin human isophane / regular insulin human",
            "Acetaminophen 325 MG / Dextromethorphan Hydrobromide 1 MG/ML / doxylamine succinate 0.417 MG/ML Oral Solution":
                "acetaminophen / dextromethorphan hydrobromide / doxylamine succinate",
            "NDA020503 200 ACTUAT Albuterol 0.09 MG/ACTUAT Metered Dose Inhaler": "albuterol",
            "12 HR Cefaclor 500 MG Extended Release Oral Tablet": "cefaclor",
            "NuvaRing 0.12/0.015 MG per 24HR 21 Day Vaginal Ring":
                "etonogestrel / ethinyl estradiol",
            "168 HR Ethinyl Estradiol 0.00146 MG/HR / norelgestromin 0.00625 MG/HR Transdermal System":
                "ethinyl estradiol / norelgestromin",
            "Abuse-Deterrent 12 HR Oxycodone Hydrochloride 15 MG Extended Release Oral Tablet":
                "oxycodone hydrochloride",
            "Kyleena intrauterine system": "levonorgestrel",
            "Verzenio": "abemaciclib",
            "Pulmozyme (dornase alfa)": "dornase alfa",
            "Not metformin supplement": "not metformin supplement",
            "Glyburide 5 MG / Metformin Hydrochloride 500 MG Oral Tablet": "glyburide / metformin",
            "Janumet (sitagliptin / metformin)": "sitagliptin / metformin",
            "Glyburide / 24 HR Metformin 500 MG Oral Tablet": "glyburide / metformin",
            "Glyburide/Metformin 500 MG Oral Tablet": "glyburide / metformin",
        }
        for source, expected in examples.items():
            with self.subTest(source=source):
                self.assertEqual(normalize_drug_name(source), expected)
        self.assertEqual(
            normalize_drug_name("Brand Q", {"brand q": "active ingredient"}),
            "active ingredient",
        )


class PrivacyLedgerTests(unittest.TestCase):
    def test_memoizes_releases_and_enforces_composed_epsilon_budget(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            ledger = PrivacyLedger(
                Path(temporary) / "privacy.sqlite",
                b"k" * 32,
                total_epsilon=0.2,
                query_epsilon=0.1,
                threshold=1,
            )
            original = {f"patient-{index}" for index in range(20)}
            other = {f"other-{index}" for index in range(20)}
            with patch("clinical_platform.privacy_ledger._sample_laplace", return_value=0):
                first = ledger.release(sorted(original))
                self.assertEqual(first, 20)
                self.assertEqual(ledger.release(sorted(original)), first)
                self.assertEqual(ledger.release(sorted(other)), 20)
                with self.assertRaisesRegex(PrivacyBudgetExhausted, "budget exhausted"):
                    ledger.release(sorted(f"third-{index}" for index in range(20)))
            if os.name != "nt":
                self.assertEqual(stat.S_IMODE(ledger.path.stat().st_mode), 0o600)

    def test_suppression_is_based_on_memoized_noisy_count(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            ledger = PrivacyLedger(
                Path(temporary) / "privacy.sqlite",
                b"k" * 32,
                total_epsilon=0.1,
                query_epsilon=0.1,
            )
            patients = {f"patient-{index}" for index in range(12)}
            with patch("clinical_platform.privacy_ledger._sample_laplace", return_value=-10):
                self.assertIsNone(ledger.release(sorted(patients)))
                self.assertIsNone(ledger.release(sorted(patients)))


class MedicationCatalogTests(unittest.TestCase):
    def test_loads_provenance_tagged_aliases_for_unseen_brands(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            folder = Path(temporary)
            _write_csv(
                folder / "medication_aliases.csv",
                ["source_label", "ingredient_names", "terminology_source", "terminology_version"],
                [["Brand Q", "Ingredient A / Ingredient B", "RxNorm", "2026-01"]],
            )
            aliases = MedicationIngestor.load_aliases(folder)
            self.assertEqual(
                normalize_drug_name("Brand Q", aliases),
                "ingredient a / ingredient b",
            )

    def test_pipeline_uses_alias_catalog_for_an_unseen_label(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            data, output = root / "data", root / "build"
            data.mkdir()
            _fixture(data)
            with (data / "medications.csv").open(newline="", encoding="utf-8") as stream:
                rows = list(csv.reader(stream))
            rows.append(["2021-01-11", "", "synthetic-0", "rx-new", "Mystery brand"])
            _write_csv(data / "medications.csv", rows[0], rows[1:])
            _write_csv(
                data / "medication_aliases.csv",
                ["source_label", "ingredient_names", "terminology_source", "terminology_version"],
                [["Mystery brand", "custom ingredient", "RxNorm", "2026-01"]],
            )
            run_pipeline(data, output)
            with DuckDBStore(output / "clinical.duckdb", read_only=True) as store:
                self.assertEqual(
                    store.connection.execute(
                        "SELECT drug_name FROM medications WHERE code = 'rx-new'"
                    ).fetchone()[0],
                    "custom ingredient",
                )

class PipelineTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        self.data, self.output = root / "data", root / "build"
        self.data.mkdir()
        _fixture(self.data)
        self.summary = run_pipeline(self.data, self.output)

    def test_research_answer_and_date_shift_invariance(self) -> None:
        self.assertEqual(self.summary["research_answer"], 11)
        self.assertEqual(independent_answer(self.data), 11)
        self.assertTrue(self.summary["date_shift_invariance_verified"])
        self.assertEqual(self.summary["normalization_metrics"]["normalized_metformin_rows"], 24)
        self.assertEqual(self.summary["normalization_metrics"]["non_numeric_observation_rows_excluded"], 5)
        with DuckDBStore(self.output / "clinical.duckdb", read_only=True) as store:
            self.assertEqual(store.queries.safe_count("drug", "glyburide"), 12)
            self.assertEqual(store.queries.safe_count("drug", "metformin"), 12)
        with DuckDBStore(self.output / "clinical.duckdb", read_only=True) as store:
            self.assertEqual(
                store.connection.execute(
                    "SELECT DISTINCT unit FROM observations WHERE code = 'unit-skew'"
                ).fetchall(),
                [("zeta-unit",)],
            )
            self.assertEqual(
                store.connection.execute(
                    "SELECT count(*) FROM observations WHERE code = 'unit-tie'"
                ).fetchone()[0],
                0,
            )
            self.assertEqual(
                store.connection.execute(
                    "SELECT count(*) FROM observations WHERE code = 'unit-skew' "
                    "AND numeric_value = 4 AND unit = 'zeta-unit'"
                ).fetchone()[0],
                1,
            )
            self.assertEqual(
                store.connection.execute(
                    "SELECT drug_name FROM medications WHERE code = 'rx-decoy'"
                ).fetchone()[0],
                "not metformin supplement",
            )
            self.assertEqual(
                store.connection.execute(
                    "SELECT drug_name FROM medications WHERE code = 'rx-combination' LIMIT 1"
                ).fetchone()[0],
                "glyburide / metformin",
            )
            self.assertEqual(
                store.connection.execute(
                    "SELECT unit FROM observations WHERE code = 'unit-text-vote'"
                ).fetchone()[0],
                "zeta-unit",
            )
        self.assertEqual(self.summary["normalization_metrics"]["observation_rows_with_imputed_unit"], 1)

    def test_patient_pseudonyms_and_audit_refs_are_stable_across_rebuilds(self) -> None:
        with DuckDBStore(self.output / "clinical.duckdb", read_only=True) as store:
            first_patient_ids = store.connection.execute(
                "SELECT patient_id FROM patients ORDER BY patient_id"
            ).fetchall()
        with (self.output / "audit.csv").open(newline="", encoding="utf-8") as stream:
            first_audit_refs = [row["record_ref"] for row in csv.DictReader(stream)]

        for name in ("clinical.duckdb", "audit.csv", "summary.json"):
            (self.output / name).unlink()
        run_pipeline(self.data, self.output)

        with DuckDBStore(self.output / "clinical.duckdb", read_only=True) as store:
            second_patient_ids = store.connection.execute(
                "SELECT patient_id FROM patients ORDER BY patient_id"
            ).fetchall()
        with (self.output / "audit.csv").open(newline="", encoding="utf-8") as stream:
            second_audit_refs = [row["record_ref"] for row in csv.DictReader(stream)]

        self.assertEqual(first_patient_ids, second_patient_ids)
        self.assertEqual(first_audit_refs, second_audit_refs)

    def test_opaque_audit_reference_can_locate_source_row_locally(self) -> None:
        with (self.output / "audit.csv").open(newline="", encoding="utf-8") as stream:
            events = [
                row for row in csv.DictReader(stream)
                if row["source_file"] == "conditions.csv" and row["reason"] == "unknown_patient"
            ]
        located_rows = {
            locate_audit_record(self.output, self.data, event["record_ref"])
            for event in events
        }
        self.assertEqual(located_rows, {("conditions.csv", 13), ("conditions.csv", 14)})

    def test_bad_input_rows_are_audited_without_identifiers(self) -> None:
        expected = {
            "unknown_patient": 2,
            "missing_or_invalid_date": 1,
            "inconsistent_unit": 2,
            "ambiguous_canonical_unit": 2,
            "missing_observation_value": 1,
            "numeric_value_missing_unit": 1,
            "duplicate_condition": 1,
            "unit_conversion_overflow": 1,
            "death_before_birth_nulled": 1,
            "condition_stop_before_start": 1,
            "medication_stop_before_start": 1,
        }
        for reason, count in expected.items():
            with self.subTest(reason=reason):
                self.assertEqual(self.summary["audit_rows_by_reason"][reason], count)
        with (self.output / "audit.csv").open(newline="", encoding="utf-8") as stream:
            audit_rows = list(csv.DictReader(stream))
        self.assertEqual(len(audit_rows), sum(self.summary["audit_rows_by_reason"].values()))
        self.assertEqual({row["reason"] for row in audit_rows}, set(self.summary["audit_rows_by_reason"]))
        self.assertEqual(
            len(audit_rows),
            len({(row["source_file"], row["record_ref"]) for row in audit_rows}),
        )

    def test_non_numeric_observations_are_excluded_without_false_duplicates(self) -> None:
        with DuckDBStore(self.output / "clinical.duckdb", read_only=True) as store:
            rows = store.connection.execute(
                "SELECT count(*) FROM observations WHERE code IN ('text-result', '10834-0') "
                "AND value_text IS NULL AND numeric_value IS NULL"
            ).fetchone()[0]
            self.assertEqual(rows, 0)
        with (self.output / "audit.csv").open(newline="", encoding="utf-8") as stream:
            audit = list(csv.DictReader(stream))
        text_rows = set()
        with (self.data / "observations.csv").open(newline="", encoding="utf-8") as stream:
            for source_row, row in enumerate(csv.DictReader(stream), start=2):
                if row["CODE"] == "text-result":
                    text_rows.add(source_row)
        text_events = []
        for event in audit:
            if event["source_file"] == "observations.csv":
                _, source_row = locate_audit_record(
                    self.output, self.data, event["record_ref"]
                )
                if source_row in text_rows:
                    text_events.append(event["reason"])
        self.assertEqual(text_events, ["non_numeric_value_redacted"] * len(text_rows))
        self.assertEqual(self.summary["audit_rows_by_reason"]["missing_observation_value"], 1)

    def test_audit_locator_uses_csv_parser_rows_when_blank_lines_exist(self) -> None:
        conditions_path = self.data / "conditions.csv"
        contents = conditions_path.read_text(encoding="utf-8")
        header, remainder = contents.split("\n", 1)
        conditions_path.write_text(header + "\n\n" + remainder, encoding="utf-8")
        with (self.output / "audit.csv").open(newline="", encoding="utf-8") as stream:
            events = [
                row for row in csv.DictReader(stream)
                if row["source_file"] == "conditions.csv" and row["reason"] == "unknown_patient"
            ]
        located_rows = {
            locate_audit_record(self.output, self.data, event["record_ref"])
            for event in events
        }
        self.assertEqual(located_rows, {("conditions.csv", 13), ("conditions.csv", 14)})

    def test_pseudonym_key_permissions_are_repaired_and_symlinks_rejected(self) -> None:
        key_path = self.output / ".permission-check.key"
        key_path.write_bytes(b"k" * 32)
        os.chmod(key_path, 0o644)
        self.assertEqual(_load_or_create_pseudonym_key(key_path), b"k" * 32)
        if os.name != "nt":
            self.assertEqual(stat.S_IMODE(key_path.stat().st_mode), 0o600)
            link_path = self.output / ".linked-key"
            link_path.symlink_to(key_path)
            with self.assertRaisesRegex(ValueError, "symbolic link"):
                _load_or_create_pseudonym_key(link_path)

    def test_count_trims_values_and_audit_export_order_is_opaque(self) -> None:
        with DuckDBStore(self.output / "clinical.duckdb", read_only=True) as store:
            self.assertEqual(store.queries.safe_count("diagnosis", " 44054006 "), 12)
        with (self.output / "audit.csv").open(newline="", encoding="utf-8") as stream:
            rows = list(csv.DictReader(stream))
        self.assertEqual(
            [(row["source_file"], row["record_ref"], row["reason"]) for row in rows],
            sorted((row["source_file"], row["record_ref"], row["reason"]) for row in rows),
        )
        self.assertTrue(all(len(row["record_ref"]) == 64 for row in rows))
        self.assertNotIn("source_row", rows[0])
        self.assertNotIn("synthetic-0", (self.output / "audit.csv").read_text(encoding="utf-8"))
        self.assertNotIn("Test Person", (self.output / "summary.json").read_text(encoding="utf-8"))
        with DuckDBStore(self.output / "clinical.duckdb", read_only=True) as store:
            tables = {row[0] for row in store.connection.execute("SHOW TABLES").fetchall()}
            self.assertEqual(tables, {"audit", "patients", "conditions", "medications", "observations"})
            patient_columns = {
                row[1] for row in store.connection.execute("PRAGMA table_info('patients')").fetchall()
            }
            self.assertEqual(patient_columns, {"patient_id", "birth_date", "death_date"})

    def test_audit_export_merges_sorted_chunks(self) -> None:
        connection = duckdb.connect(":memory:")
        self.addCleanup(connection.close)
        connection.execute(
            "CREATE TEMP TABLE audit_events "
            "(source_file VARCHAR, source_row BIGINT, reason VARCHAR)"
        )
        connection.executemany(
            "INSERT INTO audit_events VALUES (?, ?, ?)",
            [("observations.csv", row, "fixture") for row in range(8205, 0, -1)],
        )
        output = self.output / "chunked-audit.csv"
        DuckDBQueryService(connection, {}, b"k" * 32).export_audit(output)
        with output.open(newline="", encoding="utf-8") as stream:
            rows = list(csv.DictReader(stream))
        self.assertEqual(len(rows), 8205)
        self.assertEqual(
            [(row["source_file"], row["record_ref"], row["reason"]) for row in rows],
            sorted((row["source_file"], row["record_ref"], row["reason"]) for row in rows),
        )

    def test_unknown_patient_reference_is_rejected_and_audited(self) -> None:
        self.assertEqual(self.summary["audit_rows_by_reason"]["unknown_patient"], 2)
        with (self.output / "audit.csv").open(newline="", encoding="utf-8") as stream:
            self.assertEqual(
                sum(
                    row["source_file"] == "conditions.csv" and row["reason"] == "unknown_patient"
                    for row in csv.DictReader(stream)
                ),
                2,
            )

    def test_invalid_medication_date_is_rejected_and_audited(self) -> None:
        self.assertEqual(self.summary["audit_rows_by_reason"]["missing_or_invalid_date"], 1)
        with (self.output / "audit.csv").open(newline="", encoding="utf-8") as stream:
            self.assertEqual(
                sum(
                    row["source_file"] == "medications.csv"
                    and row["reason"] == "missing_or_invalid_date"
                    for row in csv.DictReader(stream)
                ),
                1,
            )

    def test_incompatible_observation_unit_is_rejected_and_audited(self) -> None:
        self.assertEqual(self.summary["audit_rows_by_reason"]["inconsistent_unit"], 2)
        with (self.output / "audit.csv").open(newline="", encoding="utf-8") as stream:
            self.assertEqual(
                sum(
                    row["source_file"] == "observations.csv"
                    and row["reason"] == "inconsistent_unit"
                    for row in csv.DictReader(stream)
                ),
                2,
            )

    def test_aggregate_below_threshold_is_suppressed(self) -> None:
        with DuckDBStore(self.output / "clinical.duckdb", read_only=True) as store:
            with self.assertRaises(PrivacySuppressed):
                store.queries.safe_count("diagnosis", "SMALL-GROUP")
            for threshold in (float("nan"), float("inf"), float("-inf")):
                with self.subTest(threshold=threshold):
                    with self.assertRaisesRegex(ValueError, "must be finite"):
                        store.queries.safe_count("lab", "4548-4", threshold)

    def test_cli_count_records_history_and_allows_same_cohort_again(self) -> None:
        database = self.output / "clinical.duckdb"
        with patch("clinical_platform.privacy_ledger._sample_laplace", return_value=0):
            self.assertEqual(count_aggregate(database, "diagnosis", "44054006"), 12)
            self.assertEqual(count_aggregate(database, "diagnosis", "44054006"), 12)
        self.assertTrue((self.output / ".clinical-platform-privacy.sqlite").is_file())


if __name__ == "__main__":
    unittest.main()
