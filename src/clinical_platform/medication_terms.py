"""Conservative medication-label cleanup and explicit supplied-brand aliases.

This module is a lightweight parser for the challenge vocabulary, not a drug
terminology database. Unknown brand names are retained as cleaned labels and
are never assigned guessed ingredients.
"""

from __future__ import annotations

import re
from collections.abc import Mapping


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


def normalize_drug_name(
    value: str | None, aliases: Mapping[str, str] | None = None
) -> str | None:
    """Clean ingredient-like labels and map only explicitly known brands."""
    if value is None or not value.strip():
        return None
    name = value.strip().casefold()
    if aliases and name in aliases:
        return aliases[name]
    for brand in _BRAND_PREFIXES:
        if name == brand or name.startswith(brand + " "):
            return _BRAND_DRUG_NAMES[brand]

    name = re.sub(r"\[[^\]]*\]", " ", name)
    name = re.sub(r"\bnda\d+\b", " ", name)
    # Remove strengths first so concentration slashes stay within one ingredient.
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
