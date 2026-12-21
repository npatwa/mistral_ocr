import csv
import re
import unicodedata
from pathlib import Path

MAPPINGS_FILE = Path("mappings.csv")

_DIACRITICS_RE = re.compile(r"[\u064B-\u0652\u0670\u0640]")
_NON_ALNUM_RE = re.compile(r"[^a-z0-9\u0600-\u06FF]")


def normalize_name(text: str | None) -> str:
    """Normalize a name for matching: NFKC, unify Arabic letter variants,
    drop diacritics/tatweel, lowercase, collapse whitespace."""
    if not text:
        return ""
    text = unicodedata.normalize("NFKC", text)
    text = _DIACRITICS_RE.sub("", text)
    text = text.replace("أ", "ا").replace("إ", "ا").replace("آ", "ا")
    text = text.replace("ة", "ه").replace("ى", "ي")
    return " ".join(text.lower().split())


def _compact(text: str) -> str:
    """Reduce to bare alphanumerics for containment matching."""
    return _NON_ALNUM_RE.sub("", text)


def load_mappings() -> list[dict[str, str]]:
    """Load mappings.csv tolerantly.

    A row with more comma-separated fields than the header (e.g. an
    unquoted comma in a customer name) makes csv.DictReader park the
    surplus values under the None key as a list, and missing fields come
    back as None. Neither may crash the load - skip the surplus list and
    coerce anything non-string to an empty string so a single malformed
    row cannot break every transcription.
    """
    if not MAPPINGS_FILE.exists():
        return []
    with MAPPINGS_FILE.open(newline="", encoding="utf-8-sig") as handle:
        return [
            {
                key: value.strip() if isinstance(value, str) else ""
                for key, value in row.items()
                if key  # None key holds surplus fields from over-long rows
            }
            for row in csv.DictReader(handle)
        ]


def lookup_customer(customer_name: str, branch: str) -> tuple[str, str]:
    """Return (customer_code, branch_code) for the given document customer and
    branch, using mappings.csv maintained by the user. Matching is tolerant of
    Arabic letter variants and OCR noise; customer matching allows containment,
    branch matching prefers the most specific entry.

    Returns ("", "") when nothing matches.
    """
    doc_customer = normalize_name(customer_name)
    doc_branch = normalize_name(branch)
    doc_branch_compact = _compact(doc_branch)
    if not doc_customer:
        return "", ""

    best: tuple[int, int, str, str] | None = None  # (score, branch_score, cc, bc)
    for row in load_mappings():
        map_customer = normalize_name(row.get("customer_name"))
        if not map_customer:
            continue
        map_compact = _compact(map_customer)
        doc_compact = _compact(doc_customer)
        if not (map_compact == doc_compact or map_compact in doc_compact or doc_compact in map_compact):
            continue

        customer_score = len(map_compact)
        branch_score = -1
        map_branch = normalize_name(row.get("branch"))
        if not map_branch:
            # Customer-level entry: applies to every branch of that customer.
            branch_score = 0
        elif doc_branch:
            map_branch_compact = _compact(map_branch)
            if map_branch_compact == doc_branch_compact:
                branch_score = 1000 + len(map_branch_compact)
            elif (
                len(map_branch_compact) >= 3
                and map_branch_compact in doc_branch_compact
            ):
                branch_score = 500 + len(map_branch_compact)

        if branch_score == -1:
            continue
        if best is None or (branch_score, customer_score) > (best[0], best[1]):
            best = (branch_score, customer_score, row.get("customer_code", ""), row.get("branch_code", ""))

    if best is None:
        # Fall back to a customer-level match without a branch.
        for row in load_mappings():
            map_customer = normalize_name(row.get("customer_name"))
            if not map_customer or normalize_name(row.get("branch")):
                continue
            map_compact = _compact(map_customer)
            doc_compact = _compact(doc_customer)
            if map_compact == doc_compact or map_compact in doc_compact or doc_compact in map_compact:
                return row.get("customer_code", ""), ""
        # The customer matches but only through rows that carry a branch
        # key which the document's branch wording did not match (e.g. the
        # annotation reads the location as "16 مخزن غرب
        # عبدالله ق 3" while the row was keyed on a different
        # branch spelling). Still return the customer's code - the
        # customer is identified with certainty - with an empty branch
        # code, rather than dropping both.
        for row in load_mappings():
            map_customer = normalize_name(row.get("customer_name"))
            if not map_customer:
                continue
            map_compact = _compact(map_customer)
            doc_compact = _compact(doc_customer)
            if map_compact == doc_compact or map_compact in doc_compact or doc_compact in map_compact:
                return row.get("customer_code", ""), ""
        return "", ""

    return best[2], best[3]
