"""Shared issuer-layout registry (Stage 3 of the multi-tenant knowledge flow).

The app "learns" a supplier's PO layout as a *profile*: which header label
means which canonical column (`"U-Gross Cost" -> price`), UOM-qualified
quantity rules, and short structural quirks. Profiles are structural only —
they never contain item rows, prices, barcodes, or buyer codes.

This module is the promotion gate between a tenant's private layout
knowledge and the shared issuer registry:

    tenant profile (private)  --validate+scrub-->  shared registry (labels only)

Three guarantees, enforced mechanically:

1. **Schema allowlist** — a profile is a fixed set of short string fields.
   There is no field where a table row, a price list or a buyer's code
   *could* live; unknown keys are rejected, not ignored.
2. **Secret scan** — every string in the profile is scanned for value-like
   content: digit runs of 4+ (barcodes, order numbers, item codes), decimal
   numbers with 2+ places (prices), and letter/digit code tokens
   (`CUST-001`, `13C173`, `UNLV027`). Any hit rejects the promotion.
3. **Audit trail** — every accepted promotion appends a human-readable diff
   to `layout_registry_log.jsonl`, so a customer can inspect the *entire*
   footprint their documents left on the shared registry.

Registry layout (`layout_registry.json`, cwd-relative like the other
user-maintained files):

    { "<issuer_key>": { profile }, ... }

Profile shape (version 1):

    {
      "schema_version": 1,
      "issuer": "Circle United General Trading Co",
      "issuer_key": "circleunitedgeneraltradingco",
      "column_map":  [{"header": "U-Gross Cost", "output_name": "price"}],
      "uom_rules":   [{"header": "Ord.Qty", "output_name": "quantity",
                       "uom_header": "UOM"}],
      "quirks":      ["later pages often drop the Total Amount header"],
      "meta":        {"tenant": "acme", "validated_orders": 3,
                      "promoted_at": "...", "note": "..."}
    }

CLI:

    python -m app.layout_registry promote profile.json [--actor NAME] [--note TEXT]
    python -m app.layout_registry show [ISSUER]
    python -m app.layout_registry export [--tenant NAME]
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

from .mappings import _compact, normalize_name

logger = logging.getLogger("mistral-doc-app")

REGISTRY_FILE = Path("layout_registry.json")
PROMOTION_LOG_FILE = Path("layout_registry_log.jsonl")
SCHEMA_VERSION = 1

# Canonical column names a mapping may target (mirrors
# docs/CUSTOMER_LAYOUT_MANUAL.md and customer_column_map.csv).
CANONICAL_OUTPUTS = frozenset(
    {
        "serial_no",
        "barcode",
        "item_code",
        "description",
        "case_quantity",
        "piece_quantity",
        "carton_quantity",
        "price",
        "unit_price",
        "selling_price",
        "total_amount",
        "total_cost",
        "purchase_total",
        "quantity",
        "required_quantity",
        "uom",
    }
)

# Generic quantity slots whose meaning is decided by the row's UOM cell;
# only these may carry a uom_header.
UOM_QUALIFIED_OUTPUTS = frozenset({"quantity", "required_quantity"})

# Structural caps: a legitimate profile is tiny. Anything larger looks like
# a data dump wearing a profile costume.
_MAX_COLUMN_MAP = 100
_MAX_UOM_RULES = 50
_MAX_QUIRKS = 20
_MAX_QUIRK_LEN = 200
_MAX_META_NOTE_LEN = 300

_ALLOWED_TOP_KEYS = frozenset(
    {"schema_version", "issuer", "issuer_key", "column_map", "uom_rules", "quirks", "meta"}
)
_ALLOWED_ENTRY_KEYS = frozenset({"header", "output_name", "uom_header"})
_ALLOWED_META_KEYS = frozenset(
    {"tenant", "validated_orders", "promoted_at", "note"}
)

# Secret-scan patterns, run against every string value in the profile.
# A hit means the "label" carries order/price/code data and the promotion
# is rejected — no exceptions, no overrides.
_DIGIT_RUN_RE = re.compile(r"\d{4,}")  # 235908, 6281006611078, 011400101190
_DECIMAL_RE = re.compile(r"\d+\.\d{2,}")  # 0.572, 27.45 — prices
_CODE_TOKEN_RE = re.compile(
    r"[A-Za-z]{1,10}[-_]\d{2,}"  # CUST-001, BR-09
    r"|[A-Za-z]+\d{2,}"  # UNLV027, 13C173-style mixes
    r"|\d{2,}[A-Za-z]"  # 13C173-style mixes, reversed
)


def issuer_key_for(name: str) -> str:
    """Stable registry key for an issuer name (same matching family as the
    per-tenant customer profiles: Arabic-variant folding, case- and
    punctuation-insensitive, alphanumerics only)."""
    return _compact(normalize_name(name or "")).lower()


def _scan_text(value: str, where: str, rejections: list[str]) -> None:
    """Reject value-like content hiding inside a structural string."""
    for pattern, label in (
        (_DIGIT_RUN_RE, "digit run of 4+ (looks like a barcode/order/code)"),
        (_DECIMAL_RE, "decimal number with 2+ places (looks like a price)"),
        (_CODE_TOKEN_RE, "letter/digit code token (looks like a buyer or item code)"),
    ):
        hit = pattern.search(value)
        if hit:
            rejections.append(
                f"{where}: contains {label}: {hit.group(0)!r}"
            )


def _scan_tree(node: object, where: str, rejections: list[str]) -> None:
    if isinstance(node, str):
        _scan_text(node, where, rejections)
    elif isinstance(node, list):
        for index, entry in enumerate(node):
            _scan_tree(entry, f"{where}[{index}]", rejections)
    elif isinstance(node, dict):
        for key, value in node.items():
            _scan_tree(value, f"{where}.{key}", rejections)


def _validate_entries(
    raw_entries: object, field: str, rejections: list[str], max_entries: int
) -> list[dict[str, str]]:
    """Validate a column_map / uom_rules list into clean string entries."""
    if not isinstance(raw_entries, list):
        rejections.append(f"{field}: must be a list")
        return []
    if len(raw_entries) > max_entries:
        rejections.append(
            f"{field}: {len(raw_entries)} entries exceeds the structural cap of {max_entries} "
            "- a profile this large looks like row data"
        )
        return []
    clean: list[dict[str, str]] = []
    for index, entry in enumerate(raw_entries):
        where = f"{field}[{index}]"
        if not isinstance(entry, dict):
            rejections.append(f"{where}: must be an object")
            continue
        unknown = set(entry) - _ALLOWED_ENTRY_KEYS
        if unknown:
            rejections.append(
                f"{where}: unknown field(s) {sorted(unknown)} - profiles carry "
                "only header/output_name/uom_header"
            )
            continue
        header = entry.get("header")
        output_name = entry.get("output_name")
        if not isinstance(header, str) or not header.strip():
            rejections.append(f"{where}: 'header' must be a non-empty string")
            continue
        if not isinstance(output_name, str) or output_name not in CANONICAL_OUTPUTS:
            rejections.append(
                f"{where}: 'output_name' must be one of the canonical column names, "
                f"got {output_name!r}"
            )
            continue
        clean_entry = {"header": header.strip(), "output_name": output_name}
        uom_header = entry.get("uom_header")
        if output_name in UOM_QUALIFIED_OUTPUTS:
            if not isinstance(uom_header, str) or not uom_header.strip():
                rejections.append(
                    f"{where}: output_name {output_name!r} needs a 'uom_header' "
                    "(the column whose cell decides case vs piece)"
                )
                continue
            clean_entry["uom_header"] = uom_header.strip()
        elif uom_header is not None:
            rejections.append(
                f"{where}: 'uom_header' is only valid with output_name "
                f"{sorted(UOM_QUALIFIED_OUTPUTS)}"
            )
            continue
        clean.append(clean_entry)
    return clean


def validate_profile(raw: object) -> tuple[dict | None, list[str]]:
    """Validate and sanitize a raw profile.

    Returns ``(clean_profile, rejections)``. ``clean_profile`` is None when
    the profile must not be promoted; ``rejections`` then says exactly why,
    in terms a customer can be shown.
    """
    rejections: list[str] = []
    if not isinstance(raw, dict):
        return None, ["profile must be a JSON object"]

    unknown_top = set(raw) - _ALLOWED_TOP_KEYS
    if unknown_top:
        rejections.append(
            f"unknown field(s) {sorted(unknown_top)} - a profile is only "
            "issuer, column_map, uom_rules, quirks and meta"
        )

    issuer = raw.get("issuer")
    if not isinstance(issuer, str) or not issuer.strip():
        rejections.append("'issuer' must be a non-empty string")
        return None, rejections
    issuer_key = issuer_key_for(issuer)
    if not issuer_key or not any(char.isalpha() for char in issuer_key):
        rejections.append("'issuer' must contain a name, not only digits/codes")
        return None, rejections
    supplied_key = raw.get("issuer_key")
    if supplied_key is not None and str(supplied_key) != issuer_key:
        rejections.append(
            f"'issuer_key' must be derived from 'issuer' (expected {issuer_key!r}, "
            f"got {supplied_key!r})"
        )

    clean: dict = {
        "schema_version": SCHEMA_VERSION,
        "issuer": issuer.strip(),
        "issuer_key": issuer_key,
    }

    clean["column_map"] = _validate_entries(
        raw.get("column_map", []), "column_map", rejections, _MAX_COLUMN_MAP
    )
    clean["uom_rules"] = _validate_entries(
        raw.get("uom_rules", []), "uom_rules", rejections, _MAX_UOM_RULES
    )
    if not clean["column_map"] and not clean["uom_rules"]:
        rejections.append(
            "profile carries no column_map or uom_rules entries - nothing to promote"
        )

    quirks = raw.get("quirks", [])
    if not isinstance(quirks, list):
        rejections.append("'quirks' must be a list of short strings")
        quirks = []
    if len(quirks) > _MAX_QUIRKS:
        rejections.append(
            f"'quirks': {len(quirks)} entries exceeds the structural cap of {_MAX_QUIRKS}"
        )
        quirks = quirks[:_MAX_QUIRKS]
    clean_quirks: list[str] = []
    for index, quirk in enumerate(quirks):
        if not isinstance(quirk, str) or not quirk.strip():
            rejections.append(f"quirks[{index}]: must be a non-empty string")
            continue
        if len(quirk) > _MAX_QUIRK_LEN:
            rejections.append(
                f"quirks[{index}]: {len(quirk)} characters exceeds {_MAX_QUIRK_LEN} "
                "- quirk notes stay generic and short"
            )
            continue
        clean_quirks.append(" ".join(quirk.split()))
    clean["quirks"] = clean_quirks

    meta_raw = raw.get("meta", {})
    if meta_raw is None:
        meta_raw = {}
    if not isinstance(meta_raw, dict):
        rejections.append("'meta' must be an object")
        meta_raw = {}
    unknown_meta = set(meta_raw) - _ALLOWED_META_KEYS
    if unknown_meta:
        rejections.append(f"meta: unknown field(s) {sorted(unknown_meta)}")
    clean_meta: dict = {}
    tenant = meta_raw.get("tenant")
    if isinstance(tenant, str) and tenant.strip():
        clean_meta["tenant"] = tenant.strip()
    validated = meta_raw.get("validated_orders")
    if validated is not None:
        if isinstance(validated, bool) or not isinstance(validated, int) or not (
            1 <= validated <= 100000
        ):
            rejections.append("meta.validated_orders must be a whole number 1..100000")
        else:
            clean_meta["validated_orders"] = validated
    note = meta_raw.get("note")
    if isinstance(note, str) and note.strip():
        if len(note) > _MAX_META_NOTE_LEN:
            rejections.append(
                f"meta.note: {len(note)} characters exceeds {_MAX_META_NOTE_LEN}"
            )
        else:
            clean_meta["note"] = " ".join(note.split())
    clean["meta"] = clean_meta

    # The scrub: no string anywhere in the profile may carry value-shaped
    # content. This runs last so the whole sanitized tree is scanned.
    _scan_tree(clean, "profile", rejections)

    if rejections:
        return None, rejections
    return clean, []


def load_registry(path: Path | str | None = None) -> dict:
    """Load the shared registry; missing or corrupt file -> empty dict."""
    path = Path(path) if path else REGISTRY_FILE
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        logger.warning("Could not read %s: %s", path, error)
        return {}
    return data if isinstance(data, dict) else {}


def _write_registry(registry: dict, path: Path) -> None:
    """Atomic write so a half-written registry can never be served."""
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(
        json.dumps(registry, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    os.replace(tmp, path)


def _profile_diff(old: dict | None, new: dict) -> list[str]:
    """Human-readable summary of what a promotion changes in the registry.

    This diff is the tenant's entire footprint on the shared knowledge —
    it is what gets shown to customers and appended to the audit log.
    """
    lines: list[str] = []
    if old is None:
        lines.append(f"new issuer: {new['issuer']}")
        old_map: dict[str, str] = {}
        old_uom: dict[str, tuple[str, str]] = {}
        old_quirks: set[str] = set()
    else:
        lines.append(f"update issuer: {new['issuer']}")
        old_map = {
            entry["header"]: entry["output_name"]
            for entry in old.get("column_map", [])
        }
        old_uom = {
            entry["header"]: (entry["output_name"], entry.get("uom_header", ""))
            for entry in old.get("uom_rules", [])
        }
        old_quirks = set(old.get("quirks", []))
    for entry in new.get("column_map", []):
        header, output = entry["header"], entry["output_name"]
        if header not in old_map:
            lines.append(f'  + "{header}" -> {output}')
        elif old_map[header] != output:
            lines.append(f'  ~ "{header}": {old_map[header]} -> {output}')
    for header, old_output in old_map.items():
        if header not in {entry["header"] for entry in new.get("column_map", [])}:
            lines.append(f'  - "{header}" (was {old_output})')
    for entry in new.get("uom_rules", []):
        header, output = entry["header"], entry["output_name"]
        uom = entry.get("uom_header", "")
        if header not in old_uom:
            lines.append(f'  + "{header}" -> {output} (UOM: {uom})')
        elif old_uom[header] != (output, uom):
            lines.append(
                f'  ~ "{header}": {old_uom[header][0]} (UOM: {old_uom[header][1]})'
                f" -> {output} (UOM: {uom})"
            )
    for header, (old_output, old_uom_header) in old_uom.items():
        if header not in {entry["header"] for entry in new.get("uom_rules", [])}:
            lines.append(f'  - "{header}" (was {old_output}, UOM: {old_uom_header})')
    for quirk in new.get("quirks", []):
        if quirk not in old_quirks:
            lines.append(f"  + note: {quirk}")
    for quirk in sorted(old_quirks - set(new.get("quirks", []))):
        lines.append(f"  - note: {quirk}")
    return lines


def promote_profile(
    raw: object,
    registry_path: Path | str | None = None,
    log_path: Path | str | None = None,
    actor: str = "",
    note: str = "",
) -> dict:
    """Validate, scrub and merge a profile into the shared registry.

    Returns ``{"accepted": True, "diff": [...], "issuer": ...}`` on success
    or ``{"accepted": False, "rejections": [...]}`` when the scrub gate
    stops the promotion. Accepted promotions are appended to the JSONL
    audit log together with their diff.
    """
    registry_path = Path(registry_path) if registry_path else REGISTRY_FILE
    log_path = Path(log_path) if log_path else PROMOTION_LOG_FILE

    clean, rejections = validate_profile(raw)
    if clean is None:
        logger.warning(
            "Promotion of %r rejected: %s",
            (raw or {}).get("issuer") if isinstance(raw, dict) else raw,
            "; ".join(rejections),
        )
        return {"accepted": False, "rejections": rejections}

    registry = load_registry(registry_path)
    old = registry.get(clean["issuer_key"])
    diff = _profile_diff(old, clean)
    promoted_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    clean["meta"]["promoted_at"] = promoted_at

    registry[clean["issuer_key"]] = clean
    try:
        _write_registry(registry, registry_path)
    except OSError as error:
        logger.error("Could not write %s: %s", registry_path, error)
        return {"accepted": False, "rejections": [f"registry write failed: {error}"]}

    log_entry = {
        "promoted_at": promoted_at,
        "actor": actor,
        "issuer": clean["issuer"],
        "issuer_key": clean["issuer_key"],
        "tenant": clean["meta"].get("tenant", ""),
        "diff": diff,
    }
    if note:
        log_entry["note"] = note
    try:
        with log_path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(log_entry, ensure_ascii=False) + "\n")
    except OSError as error:
        # Registry write succeeded; the audit append is best-effort but loud.
        logger.error("Could not append to %s: %s", log_path, error)

    logger.info(
        "Promoted layout profile for %s (%d change(s))", clean["issuer"], len(diff)
    )
    return {"accepted": True, "diff": diff, "issuer": clean["issuer"]}


def export_contributions(
    log_path: Path | str | None = None, tenant: str | None = None
) -> list[dict]:
    """Every promotion a tenant contributed — the 'what did you share?'
    view handed to customers. Filtered by tenant name when given."""
    log_path = Path(log_path) if log_path else PROMOTION_LOG_FILE
    if not log_path.exists():
        return []
    entries: list[dict] = []
    try:
        with log_path.open(encoding="utf-8") as handle:
            for line in handle:
                line = line.strip()
                if not line:
                    continue
                try:
                    entry = json.loads(line)
                except ValueError:
                    continue
                if isinstance(entry, dict) and (
                    tenant is None or entry.get("tenant") == tenant
                ):
                    entries.append(entry)
    except OSError as error:
        logger.warning("Could not read %s: %s", log_path, error)
    return entries


def _main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m app.layout_registry",
        description="Promote and inspect shared issuer-layout profiles.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    promote_parser = sub.add_parser("promote", help="validate + merge a profile JSON")
    promote_parser.add_argument("profile", help="path to the profile JSON file")
    promote_parser.add_argument("--actor", default="", help="who is promoting")
    promote_parser.add_argument("--note", default="", help="why / source of the profile")

    show_parser = sub.add_parser("show", help="print the registry (or one issuer)")
    show_parser.add_argument("issuer", nargs="?", default="", help="issuer name or key")

    export_parser = sub.add_parser("export", help="list a tenant's promotions")
    export_parser.add_argument("--tenant", default=None)

    args = parser.parse_args(argv)

    if args.command == "promote":
        try:
            raw = json.loads(Path(args.profile).read_text(encoding="utf-8"))
        except (OSError, ValueError) as error:
            print(f"Could not read profile: {error}", file=sys.stderr)
            return 2
        result = promote_profile(raw, actor=args.actor, note=args.note)
        if result["accepted"]:
            print(f"Accepted for {result['issuer']}:")
            for line in result["diff"]:
                print(line)
            return 0
        print("REJECTED - the profile may not be promoted:", file=sys.stderr)
        for rejection in result["rejections"]:
            print(f"  - {rejection}", file=sys.stderr)
        return 1

    if args.command == "show":
        registry = load_registry()
        if args.issuer:
            key = issuer_key_for(args.issuer)
            profile = registry.get(key) or registry.get(args.issuer)
            if not profile:
                print(f"No registry entry for {args.issuer!r}")
                return 1
            print(json.dumps(profile, ensure_ascii=False, indent=2))
            return 0
        print(json.dumps(registry, ensure_ascii=False, indent=2))
        return 0

    if args.command == "export":
        entries = export_contributions(tenant=args.tenant)
        if not entries:
            print("No promotions recorded." if args.tenant is None else
                  f"No promotions recorded for tenant {args.tenant!r}.")
            return 0
        for entry in entries:
            print(f"{entry.get('promoted_at', '')}  {entry.get('issuer', '')}"
                  f"  (tenant: {entry.get('tenant', '') or '-'})")
            for line in entry.get("diff", []):
                print(f"    {line}")
        return 0

    return 2


if __name__ == "__main__":
    raise SystemExit(_main())
