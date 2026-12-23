"""Per-customer OCR-reliability watch list.

Some suppliers'/stores' documents persistently mis-read under OCR: table
cells split or shift, headers drop labels, barcodes garble. Converter
repairs cover the patterns we know, but the output for those customers
should always be treated as low-confidence and reviewed by a human before
it is trusted.

The watch list lives in ``review_customers.csv`` next to ``mappings.csv``
(cwd-relative, like the other user-maintained files):

    customer_name,reason
    Circle United General Trading Co,OCR splits/shifts table cells on some pages
    جمعية أبو حليفة التعاونية,scanned copies: garbled item descriptions

``#`` lines are comments. Matching is normalized: case-folded, Arabic
diacritics and letter variants folded, punctuation and extra whitespace
collapsed; either name may contain the other, so short aliases also work.
"""

from __future__ import annotations

import csv
import logging
import re
from pathlib import Path

logger = logging.getLogger(__name__)

REVIEW_FILE = Path("review_customers.csv")

# Minimum normalized-token length for substring matching, so a one- or
# two-letter alias can never match half the registry.
_MIN_SUBSTRING_LEN = 4

_DIACRITICS_RE = re.compile(r"[\u064B-\u0652\u0670\u0640]")
_PUNCT_RE = re.compile(r"[^\w\u0600-\u06FF]+")
_WS_RE = re.compile(r"\s+")


def normalize_customer_name(name: str) -> str:
    """Fold Arabic letter variants, diacritics, case and punctuation."""
    text = name or ""
    text = _DIACRITICS_RE.sub("", text)
    # Alef/yeh/teh-marbuta variants fold onto their bare forms.
    text = text.replace("\u0623", "\u0627").replace("\u0625", "\u0627")
    text = text.replace("\u0622", "\u0627").replace("\u0649", "\u064a")
    text = text.replace("\u0629", "\u0647")
    text = _PUNCT_RE.sub(" ", text)
    return _WS_RE.sub(" ", text).casefold().strip()


def load_review_customers() -> list[dict[str, str]]:
    """Read the watch list; malformed rows are tolerated, not fatal."""
    if not REVIEW_FILE.exists():
        return []
    try:
        with REVIEW_FILE.open(newline="", encoding="utf-8-sig") as handle:
            entries: list[dict[str, str]] = []
            for row in csv.reader(handle):
                cells = [(cell or "").strip() for cell in row]
                if not any(cells):
                    continue
                if cells[0].startswith("#"):
                    continue  # comment line
                if cells[0].lower() == "customer_name":
                    continue  # header line
                if cells[0]:
                    entries.append(
                        {"customer_name": cells[0], "reason": cells[1] if len(cells) > 1 else ""}
                    )
            return entries
    except (OSError, csv.Error, UnicodeDecodeError) as error:
        logger.warning("Could not read %s: %s", REVIEW_FILE, error)
        return []


def match_review_customer(name: str) -> str | None:
    """The watch-list reason for this customer, or None when not listed.

    Accepts either side of the registry entry containing the other after
    normalization, so "Circle United" matches "Circle United General
    Trading Co" and the Arabic name matches regardless of letter variants.
    """
    needle = normalize_customer_name(name)
    if not needle:
        return None
    for entry in load_review_customers():
        listed = normalize_customer_name(str(entry.get("customer_name") or ""))
        if not listed:
            continue
        if listed == needle or (
            _MIN_SUBSTRING_LEN <= len(needle) and needle in listed
        ) or (
            _MIN_SUBSTRING_LEN <= len(listed) and listed in needle
        ):
            return str(entry.get("reason") or "")
    return None
