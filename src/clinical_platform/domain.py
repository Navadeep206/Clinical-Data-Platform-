"""Pure rules shared by ingestion, query, and privacy layers."""

from __future__ import annotations

import hashlib

DIABETES_CODE = "44054006"
HBA1C_CODE = "4548-4"
HBA1C_UNIT = "%"
UNIT_CONVERSION = ("10834-0", "g/dL", "g/L", 10.0)


class PrivacySuppressed(Exception):
    """Raised when an aggregate could expose a group smaller than ten."""


def normalize_unit(value: str | None) -> str | None:
    if value is None or not value.strip():
        return None
    unit = value.strip()
    aliases = {
        "%": "%",
        "percent": "%",
        "percentage": "%",
        "mg/dl": "mg/dL",
        "mmol/l": "mmol/L",
        "mmol/mol": "mmol/mol",
        "u/l": "U/L",
        "[iu]/l": "U/L",
        "g/dl": "g/dL",
    }
    return aliases.get(unit.casefold(), unit)


def patient_shift_days(pseudonym: str) -> int:
    """Return a stable, patient-specific shift in the range [-365, 365]."""
    digest = hashlib.sha256(pseudonym.encode("utf-8")).digest()
    value = int.from_bytes(digest[:4], "big") % 730 - 365
    return value + 1 if value >= 0 else value
