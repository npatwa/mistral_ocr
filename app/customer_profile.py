"""Per-customer column interpretation profiles.

Every customer prints a purchase order in their own layout: the same
physical column can mean different things (case qty vs piece qty vs price)
depending on who issued the document. `customer_column_map.csv` lets the
user record, per customer, how that customer's header labels map onto the
app's canonical column names:

    customer,header,output_name[,uom_header]

The optional 4th column names a second header whose cell qualifies the
first — e.g. a generic quantity column whose case/piece meaning depends on
the row's UOM cell (`nesto,ord. qty,quantity,uom`).

- `customer`    — the customer (store) the PDF is addressed to, as printed
                  in the document header. Matched tolerantly: case,
                  punctuation and Arabic letter variants are ignored, and a
                  partial match ("nesto" vs "Nesto Hypermarket Kuwait")
                  is accepted. The longest matching profile wins.
- `header`      — the label as it appears in that customer's table header
                  (matched the same way as `column_map.csv` entries).
- `output_name` — a canonical column name (e.g. piece_quantity,
                  case_quantity, price, total_amount, item_code, barcode,
                  description, serial_no).

Precedence in `_map_column_name`: customer profile → global
`column_map.csv` → built-in map.

Detection uses the document annotation's `customer_name` field (read from
the PDF header). If no profile matches, transcription behaves exactly as
before and the customer is flagged in transcription_history.json and the
store metadata so the user can add rows to the CSV from the backend.
"""

import csv
import contextvars
from pathlib import Path

from .mappings import normalize_name, _compact

CUSTOMER_MAP_FILE = Path("customer_column_map.csv")

# Cache keyed on (mtime_ns, size) so CSV edits take effect without a
# server restart — same pattern as column_map.csv.
_profiles_cache: tuple[tuple[int, int], dict[str, dict[str, str]]] | None = None

# Active profile for the current transcription. contextvars are safe across
# the thread pools used by the retry OCR pass and the endpoint's eager CSV
# conversion, and avoid changing any function signatures.
_active_profile: contextvars.ContextVar[dict[str, str] | None] = (
    contextvars.ContextVar("active_customer_profile", default=None)
)
_active_key: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "active_customer_profile_key", default=None
)


def load_customer_profiles() -> dict[str, dict[str, str]]:
    """Load per-customer label→column maps from customer_column_map.csv.

    Returns a dict keyed by normalized customer name, each holding
    `{canonical_header: output_name}`. Comment lines (`#`) and malformed
    rows are skipped.
    """
    global _profiles_cache
    try:
        stat = CUSTOMER_MAP_FILE.stat()
    except OSError:
        return {}
    cache_key = (stat.st_mtime_ns, stat.st_size)
    if _profiles_cache and _profiles_cache[0] == cache_key:
        return _profiles_cache[1]

    # Lazy import: csv_convert imports this module at top level, and
    # _canonical_header lives there.
    from .csv_convert import _canonical_header

    profiles: dict[str, dict[str, str]] = {}
    try:
        with CUSTOMER_MAP_FILE.open(encoding="utf-8-sig", newline="") as handle:
            for row in csv.reader(handle):
                if len(row) < 3:
                    continue
                customer, header, output_name = (
                    row[0].strip(),
                    row[1].strip(),
                    row[2].strip(),
                )
                if (
                    not customer
                    or not header
                    or not output_name
                    or customer.startswith("#")
                ):
                    continue
                if customer.lower() == "customer":
                    continue
                key = normalize_name(customer)
                if not key:
                    continue
                entry = profiles.setdefault(key, {})
                entry[_canonical_header(header)] = output_name
                # Optional 4th column: a second header whose cell qualifies
                # the first — e.g. a generic quantity column whose meaning
                # (case vs piece) depends on the row's UOM cell. Mapping the
                # qualifier label to the canonical `uom` name lets the
                # converter's per-row UOM logic do the case/piece split.
                if len(row) >= 4 and row[3].strip() and not row[3].strip().startswith("#"):
                    uom_header = row[3].strip()
                    if uom_header.lower() != "uom_header":
                        entry[_canonical_header(uom_header)] = "uom"
    except (OSError, csv.Error, UnicodeDecodeError):
        return {}
    _profiles_cache = (cache_key, profiles)
    return profiles


def detect_customer_key(customer_name: str | None) -> str | None:
    """Match a document's customer name against the profile registry.

    Tolerant containment matching on compacted names (letters/digits only):
    either side may contain the other, so "nesto" matches
    "Nesto Hypermarket Kuwait" and vice versa. The longest match wins when
    several profiles overlap. Returns the normalized profile key or None.
    """
    if not customer_name:
        return None
    doc_compact = _compact(normalize_name(customer_name))
    if not doc_compact:
        return None
    best_key: str | None = None
    best_len = 0
    for key in load_customer_profiles():
        profile_compact = _compact(key)
        if not profile_compact:
            continue
        if profile_compact == doc_compact or (
            profile_compact in doc_compact or doc_compact in profile_compact
        ):
            if len(profile_compact) > best_len:
                best_key = key
                best_len = len(profile_compact)
    return best_key


def activate(customer_name: str | None) -> tuple:
    """Activate the matching customer profile for the current context.

    Returns opaque tokens to pass to `deactivate`.
    """
    key = detect_customer_key(customer_name)
    profile = load_customer_profiles().get(key) if key else None
    return (
        _active_profile.set(profile),
        _active_key.set(key),
    )


def deactivate(tokens: tuple) -> None:
    """Restore the previous profile context."""
    profile_token, key_token = tokens
    _active_profile.reset(profile_token)
    _active_key.reset(key_token)


def active_profile() -> dict[str, str] | None:
    """The label→column map for the active customer, if any."""
    return _active_profile.get()


def active_profile_key() -> str | None:
    """The normalized key of the active customer profile, if any."""
    return _active_key.get()
