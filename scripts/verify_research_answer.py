"""Independent source-CSV check for the submission's research answer.

This deliberately does not import the pipeline, its normalization helpers, or
its database. It streams the supplied CSVs and applies the cohort definition
directly so the reported answer has an independent, reproducible reference.
"""

from __future__ import annotations

import argparse
import csv
import json
import math
import re
from datetime import date
from calendar import monthrange
from pathlib import Path


DIABETES_CODE = "44054006"
HBA1C_CODE = "4548-4"
EXPECTED_SUPPLIED_SNAPSHOT_ANSWER = 66
METFORMIN_INGREDIENT = re.compile(
    r"^(?:metformin|glucophage|fortamet|glumetza|riomet)(?=$|[\s(/\d])", re.I
)
METFORMIN_BRANDS = re.compile(r"^(?:janumet)(?=$|[\s(/\d])", re.I)
STRENGTH = re.compile(
    r"\b\d+(?:\.\d+)?\s*(?:mg|mcg|g|ml|iu|unt|units?|meq|actuat)"
    r"(?:\s*/\s*(?:\d+(?:\.\d+)?\s*)?(?:mg|mcg|g|ml|iu|unt|units?|actuat|hr))?\b",
    re.I,
)
DOSAGE = re.compile(
    r"\b(?:oral|injectable|intravenous|intramuscular|subcutaneous|extended release|"
    r"delayed release|tablet|capsule|solution|suspension|injection|pack)\b", re.I
)


def _parse_date(value: str | None) -> date | None:
    if not value:
        return None
    try:
        return date.fromisoformat(value[:10])
    except ValueError:
        return None


def _eighteenth_birthday(birth_date: date) -> date:
    year = birth_date.year + 18
    day = min(birth_date.day, monthrange(year, birth_date.month)[1])
    return date(year, birth_date.month, day)


def _contains_metformin_ingredient(description: str) -> bool:
    """Recognize ingredient-leading generic/combination labels independently."""
    value = re.sub(r"\[[^\]]*\]", " ", description).casefold()
    if METFORMIN_BRANDS.match(value.strip()):
        return True
    value = STRENGTH.sub(" ", value)
    for part in re.split(r"\s*/\s*", value):
        part = re.sub(r"^(?:(?:abuse-deterrent\s+)?\d+\s*hr\s+)+", "", part)
        part = DOSAGE.sub(" ", part)
        part = re.sub(r"\s+", " ", part).strip(" /-()")
        if METFORMIN_INGREDIENT.match(part):
            return True
    return False


def _rows(path: Path):
    with path.open(newline="", encoding="utf-8-sig") as stream:
        yield from csv.DictReader(stream)


def independent_answer(data_dir: Path) -> int:
    birth_dates: dict[str, date] = {}
    for row in _rows(data_dir / "patients.csv"):
        patient_id = (row.get("Id") or row.get("PATIENT") or "").strip()
        birth_date = _parse_date((row.get("BIRTHDATE") or row.get("BIRTH_DATE") or "").strip())
        if patient_id and birth_date:
            birth_dates.setdefault(patient_id, birth_date)

    diabetes_patients = set()
    for row in _rows(data_dir / "conditions.csv"):
        patient_id = (row.get("PATIENT") or row.get("Id") or "").strip()
        code = (row.get("CODE") or row.get("LOINC") or "").strip()
        if patient_id and code == DIABETES_CODE:
            diabetes_patients.add(patient_id)

    first_metformin: dict[str, date] = {}
    for row in _rows(data_dir / "medications.csv"):
        patient_id = (row.get("PATIENT") or row.get("Id") or "").strip()
        description = (row.get("DESCRIPTION") or row.get("VALUE") or "").strip()
        start_date = _parse_date((row.get("START") or "").strip())
        if not patient_id or not start_date or not _contains_metformin_ingredient(description):
            continue
        previous = first_metformin.get(patient_id)
        if previous is None or start_date < previous:
            first_metformin[patient_id] = start_date

    eligible = {
        patient_id
        for patient_id, medication_date in first_metformin.items()
        if patient_id in diabetes_patients
        and patient_id in birth_dates
        and medication_date >= _eighteenth_birthday(birth_dates[patient_id])
    }
    qualifying_hba1c = set()
    for row in _rows(data_dir / "observations.csv"):
        patient_id = (row.get("PATIENT") or row.get("Id") or "").strip()
        if patient_id not in eligible:
            continue
        if (row.get("CODE") or row.get("LOINC") or "").strip() != HBA1C_CODE:
            continue
        unit = (row.get("UNITS") or row.get("UNIT") or "").strip().casefold()
        if unit not in {"%", "percent", "percentage"}:
            continue
        observed = _parse_date((row.get("DATE") or "").strip())
        if observed is None or observed <= first_metformin[patient_id]:
            continue
        try:
            value = float((row.get("VALUE") or "").strip())
        except ValueError:
            continue
        if math.isfinite(value) and value > 5.7:
            qualifying_hba1c.add(patient_id)
    return len(qualifying_hba1c)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, required=True)
    parser.add_argument("--summary", type=Path, required=True)
    args = parser.parse_args()
    expected = independent_answer(args.data_dir)
    recorded = json.loads(args.summary.read_text(encoding="utf-8"))["research_answer"]
    print(f"Independent source-CSV answer: {expected}")
    print(f"Pinned supplied-snapshot reference: {EXPECTED_SUPPLIED_SNAPSHOT_ANSWER}")
    print(f"Pipeline summary answer: {recorded}")
    if expected != EXPECTED_SUPPLIED_SNAPSHOT_ANSWER or recorded != expected:
        print("FAIL: independent and pipeline answers differ")
        return 1
    print("PASS: independent source-CSV answer matches the pipeline")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
