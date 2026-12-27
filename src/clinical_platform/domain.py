"""Pure rules shared by ingestion, query, and privacy layers."""

from __future__ import annotations

import hashlib
import re

DIABETES_CODE = "44054006"
HBA1C_CODE = "4548-4"
HBA1C_UNIT = "%"
UNIT_CONVERSION = ("10834-0", "g/dL", "g/L", 10.0)

_BRAND_DRUG_NAMES = {
    "levora": "levonorgestrel / ethinyl estradiol",
    "yaz": "drospirenone / ethinyl estradiol",
    "trinessa": "norgestimate / ethinyl estradiol",
    "camila": "norethindrone",
    "jolivette": "norethindrone",
    "natazia": "dienogest / estradiol valerate",
    "errin": "norethindrone",
    "seasonique": "levonorgestrel / ethinyl estradiol",
    "norinyl": "norethindrone / mestranol",
    "ortho tri-cyclen": "norgestimate / ethinyl estradiol",
    "estrostep fe": "norethindrone acetate / ethinyl estradiol / ferrous fumarate",
    "nuvaring": "etonogestrel / ethinyl estradiol",
    "kyleena": "levonorgestrel",
    "liletta": "levonorgestrel",
    "mirena": "levonorgestrel",
    "janumet": "sitagliptin / metformin",
    "verzenio": "abemaciclib",
    "pulmozyme": "dornase alfa",
}
_BRAND_PREFIXES = tuple(sorted(_BRAND_DRUG_NAMES, key=len, reverse=True))
_STRENGTH = re.compile(
    r"\b\d+(?:\.\d+)?\s*(?:mg|mcg|g|ml|iu|unt|units?|meq|actuat)"
    r"(?:\s*/\s*(?:\d+(?:\.\d+)?\s*)?(?:mg|mcg|g|ml|iu|unt|units?|actuat|hr))?\b",
    re.IGNORECASE,
)
_DOSAGE_FORM = re.compile(
    r"\b(?:oral|injectable|intravenous|intramuscular|subcutaneous|topical|mucosal|"
    r"inhalant|extended release|delayed release|dry powder|metered dose|prefilled syringe|"
    r"chewable|tablet|capsule|inhaler|solution|suspension|injection|spray|prefilled|"
    r"actuat|day pack|release|transdermal system|vaginal ring|ring|pack)\b",
    re.IGNORECASE,
)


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


def normalize_drug_name(value: str | None) -> str | None:
    """Normalize supplied medication labels to ingredient names where known."""
    if value is None or not value.strip():
        return None
    name = value.strip().casefold()
    for brand in _BRAND_PREFIXES:
        if name == brand or name.startswith(brand + " "):
            return _BRAND_DRUG_NAMES[brand]

    name = re.sub(r"\[[^\]]*\]", " ", name)
    name = re.sub(r"\bnda\d+\b", " ", name)
    # Remove strength expressions first so a slash in a concentration such as
    # 1 MG/ML is not mistaken for an ingredient separator. Ingredient slashes
    # themselves do not require surrounding spaces in source labels.
    name = _STRENGTH.sub(" ", name)
    ingredient_parts = re.split(r"\s*/\s*", name)
    normalized_parts = []
    for part in ingredient_parts:
        part = re.sub(r"^(?:(?:abuse-deterrent\s+)?\d+\s*hr\s+)+", "", part)
        part = re.sub(r"^24\s*hr\s+", "", part)
        part = _DOSAGE_FORM.sub(" ", part)
        part = re.sub(r"\b(?:hr|day)\b", " ", part)
        part = re.sub(r"[()]", " ", part)
        part = re.sub(r"\s+", " ", part).strip(" /-")
        if re.match(r"^(?:metformin|glucophage|fortamet|glumetza|riomet)(?:[^a-z]|$)", part):
            part = "metformin"
        if part:
            normalized_parts.append(part)
    normalized = " / ".join(normalized_parts)
    return normalized or None


def patient_shift_days(pseudonym: str) -> int:
    """Return a stable, patient-specific shift in the range [-365, 365]."""
    digest = hashlib.sha256(pseudonym.encode("utf-8")).digest()
    value = int.from_bytes(digest[:4], "big") % 730 - 365
    return value + 1 if value >= 0 else value
