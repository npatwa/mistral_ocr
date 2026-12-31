import csv
import io
import logging
import re
import unicodedata
from pathlib import Path

from .customer_profile import activate, active_profile, deactivate
from .mappings import lookup_customer
from .models import Transcription

logger = logging.getLogger(__name__)

STORE_UOM_RULES = {
    "kw_dc1_sanad": "pieces",
}

# User-maintained table-header synonyms (see column_map.csv).
COLUMN_MAP_FILE = Path("column_map.csv")

ARABIC_RE = re.compile(r"[\u0600-\u06FF]")


def contains_arabic(text: str | None) -> bool:
    return bool(text and ARABIC_RE.search(text))

# Maps Arabic table headers (as produced by OCR) to English column names.
ARABIC_COLUMN_MAP = {
    "الصنف": "item",
    "الأصناف": "items",
    "الاصناف": "items",  # plain alef variant
    "البيان": "description",
    "الوصف": "description",
    "الكمية": "quantity",
    # Pack-size labels (pieces per carton) in co-op tables (Seddiq 4179+,
    # Jahra 13C117): العدد/عدد sit next to the unit column and hold the pack
    # size, while the ordered quantity lives in a separate الكمية column.
    # Mapping them to the generic quantity made the pack size (12) win the
    # case-quantity column over the ordered cartons (2). They get their own
    # inert name so ITEM_COLUMN_SOURCES never picks them up.
    "العدد": "pack_size",
    "عدد": "pack_size",
    "سعر الوحدة": "unit_price",
    "السعر": "price",
    "الاجمالي": "total",
    "الإجمالي": "total",
    "الاجمالى": "total",
    "المجموع": "total",
    "الوحدة": "uom",
    "وحدة القياس": "uom",
    "كود": "item_code",
    "كود الصنف": "item_code",
    "رقم الصنف": "item_code",
    "رقم السله": "item_code",
    "رقم السلعة": "item_code",  # "item number" (سلعة/سلة OCR variants)
    "رمز السلعة": "item_code",  # "item code" (13C117 co-op layout)
    "رمز السله": "item_code",
    "رقم": "item_code",  # bare "number" - item no. column (13C171 co-op)
    "اسم الصنف": "description",  # item name (13C171 co-op layout)
    "كمية مطلوبة": "required_quantity",  # quantity required (13C171)
    "تكلفة الوحدة": "unit_price",  # unit cost (13C171)
    "ت": "unit_price",  # OCR-truncated unit-cost header (13C171 page 9)
    "ج شرا": "purchase_total",  # OCR-truncated ج الشراء (13C171)
    "ج شراء": "purchase_total",  # abbreviated ج الشراء without ال (13C171)
    "سعر شراء الوحدة": "price",  # unit purchase price
    "سعر الشراء": "price",  # unit purchase price (Jabriya 13C142 layout)
    "باركود": "barcode",
    "التاريخ": "date",
    "الملاحظات": "notes",
    "الاسم": "name",
    "مجاني": "free",
    "مجني": "free",
    "مجان": "free",
    "مجانئ": "free",
    "المجاني": "free_amount",
    "التركيز": "barcode",
    "البنوك": "barcode",
    "عدد الكراتين": "cartons_count",
    "اسم الجمعية": "association_name",
    # Under a multi-level header (e.g. الكمية spanning حبة | كرتون) these
    # sub-headers combine into quantity_pieces / quantity_cartons, i.e. the
    # piece and carton quantity columns.
    "قطع": "pieces",
    "قطعة": "pieces",
    "حبة": "pieces",
    "حبه": "pieces",  # plain ه variant
    "حبات": "pieces",
    "كرتون": "cartons",
    "كرتونة": "cartons",
    "كرتونات": "cartons",
    "كراتين": "cartons",
    "كرون": "cartons",  # OCR spelling missing the ت (Mubarak Kabeer co-op)
    "خرائن": "cartons",
    "خزائن": "cartons",
    "حالات": "cases",
    "علبة": "box",
    "علب": "boxes",
    "قيمة المجني": "free_goods_value",
    "قيمة المجاني": "free_goods_value",
    "سعر البيع الأساسي": "base_selling_price",
    "سعر البيع": "selling_price",
    "التكلفة الأساسية": "base_cost",
    "التكلفة": "cost",
    "الحد": "limit",
    "الكميات المطلوبة": "required_quantity",
    "الباركود": "barcode",
    "البنوكود": "barcode",
    "البركود": "barcode",  # OCR typo: missing alef
    "م": "serial_no",
    "الرمز": "serial_no",  # co-op line-number column (Jahra 13C117)
    "اجمالي الشراء": "purchase_total",
    "ج. الشراء": "purchase_total",  # abbreviated "اجمالي الشراء"
    "اسم الصف": "description",  # item name (13C108 style layout)
    "رقم الصف": "item_code",  # item number
    "تكلفه": "price",  # unit cost = the price paid per carton
    "اجمالي بيع": "sales_total",
    "اجمالي البيع": "sales_total",  # with definite article (Jabriya 13C142)
    "اجمالي تكلفة": "total_cost",
    "اجمالي التكلفة": "total_cost",  # with definite article
    "فروق الأسعار": "price_differences",
    "اجمالي المجاني": "total_free",
    "الصافي": "net_total",
    # English headers (City Hypermarket style LPOs)
    "no": "serial_no",
    "no.": "serial_no",
    "uom": "uom",
    "description product code/bar code/reference": "description",
    "ordered quantity pack loose": "required_quantity",
    "ordered pack": "ordered_pack",  # City Hypermarket carton count (UOM = CTN:PCS/6)
    "quantity loose": "loose_quantity",  # City Hypermarket non-carton pieces
    "unit price kd": "unit_price",
    "net amount kd": "total",
    "gross amount discount": "gross_total",
    # English headers (LuLu style LPOs)
    "item": "serial_no",  # English line-number column; Arabic الصنف maps to "item"
    "article": "item_code",
    "article description": "description",
    "net price": "price",
    "total value": "total",
    # English headers (MAF Retail style LPOs)
    "barcode": "barcode",  # plain English header
    "item code": "item_code",  # plain English header
    "description": "description",  # plain English header
    "required quantity": "required_quantity",  # plain English header
    "ordered quantity": "required_quantity",  # plain English header
    "purchase total": "purchase_total",  # plain English header
    "sales total": "sales_total",  # plain English header
    "bar code": "barcode",
    "item description": "description",
    "supplier ref": "supplier_ref",  # MAF's only item-code column
    "qty uc": "pieces",  # UC = consumer units, i.e. pieces
    "f.pri b. tax": "price",
    "total b. tax": "total",
    # English headers (Sultan Center / TSC style purchase orders)
    "seq#": "serial_no",
    "barcode / mfg #": "barcode",
    "item desc": "description",
    "unit quantity": "quantity_pieces",  # total units; Case Qty = Unit Quantity / Case Size
    "case qty": "quantity_cartons",
    "unit cost": "unit_price",
    "total cost": "total_cost",
    "std unit": "uom",
    # English headers (Tawseel / Unilever Intl style purchase orders)
    "qty by pcs": "quantity_pieces",  # total pieces ordered = the piece quantity
    "qty by unit": "qty_by_unit",  # "1 Carton" / "12 Piece": the unit word routes case vs piece
    "unit size": "pack_size",  # pieces per carton; inert context column
    "cost": "price",  # price per ordered unit (per carton or per piece)
    # English headers (Drops General Trading style LPOs)
    "seq": "serial_no",
    "item no.": "item_code",
    "display name": "description",
    "unit": "uom",  # e.g. "Carton of 12" / "Each"
    "ord. qty": "required_quantity",  # ordered quantity, counted in the UNIT column
    "total ea": "quantity_pieces",  # total eaches = ORD. QTY x pack size
    "unit price": "unit_price",
    "net amt.": "total",
    # English headers (Grand Hypermarket style LPOs)
    "sl": "serial_no",
    "art code": "item_code",  # the customer's own article code
    "order qty": "required_quantity",  # counted in the UOM column (PCK = case)
    "net cost": "price",
    "u net cost": "unit_price",  # Circle Co bilingual "صافي تكلفة الوحدة U-Net Cost"
    "u gross cost": "base_selling_price",  # pre-discount unit cost
    "total amount": "total_amount",
    "المواصفات": "description",
    "ord q": "required_quantity",  # Mark & Save truncated "Ord.Qty"
    "unit cos": "unit_price",  # Mark & Save truncated "Unit.Cos(t)"
    "vendor ref": "supplier_ref",  # item-code fallback like MAF's Supplier Ref.
    "net value": "total",
    # English headers (Kabayan Hypermarket style purchase orders)
    "sr.no.": "serial_no",
    "qty": "quantity",
    "amount": "total",
    # English headers (Monoprix / SymphonyAI Retail purchase orders)
    "quantity ordered": "required_quantity_cartons",  # ordered packs (PU type PCK)
    "sku quantity": "required_quantity_pieces",  # total pieces = SKU/PU x packs
    "gr. purch. price": "unit_price",
    "net purchase price": "unit_price",
    "total net purchase price": "total_amount",
    # English headers (Nesto Hypermarket style purchase orders)
    "s.no": "serial_no",
    "tot.cost": "total_cost",
    "gross total": "total",
}


_DIACRITICS_RE = re.compile(r"[\u064B-\u0652\u0670\u0640]")


def _normalize_arabic(name: str) -> str:
    """Unify Arabic letter variants so OCR spelling differences still match
    (hamza forms -> plain alef, ta-marbuta -> ha, alef maqsura -> ya)."""
    normalized = unicodedata.normalize("NFKC", name)
    normalized = _DIACRITICS_RE.sub("", normalized)
    for source, target in (("أ", "ا"), ("إ", "ا"), ("آ", "ا"), ("ة", "ه"), ("ى", "ي")):
        normalized = normalized.replace(source, target)
    return normalized


# Punctuation (dots, slashes, hashes, ...) is folded to spaces so OCR header
# variants like "Ord.Qty", "ord. qty" and "ord qty" all share one lookup key.
_HEADER_PUNCT_RE = re.compile(r"[^\w\s]+", re.UNICODE)


def _canonical_header(name: str) -> str:
    """Fold a column header to its lookup key: NFKC, Arabic letter/diacritic
    folding, lowercased, punctuation replaced by spaces, whitespace squeezed
    ("Unit.Cost" and "unit cost" both become "unit cost")."""
    key = _HEADER_PUNCT_RE.sub(" ", _normalize_arabic(name))
    return " ".join(key.split()).lower()


# Lookup table with normalized, lowercased keys, built once at import time.
# (lower() is a no-op for Arabic but makes English headers case-insensitive.)
_NORMALIZED_COLUMN_MAP = {
    _canonical_header(name): mapped for name, mapped in ARABIC_COLUMN_MAP.items()
}


# Cache for column_map.csv, invalidated when the file changes on disk so
# edits take effect without restarting the server.
_COLUMN_MAP_CACHE: tuple[tuple[int, int], dict[str, str]] | None = None


def _user_column_map() -> dict[str, str]:
    """Load user-maintained header synonyms from column_map.csv.

    Rows are `header,output_name`; lines starting with '#' are comments.
    Keys are normalized the same way as the built-in map (Arabic letter
    variants folded, lowercased). Returns an empty dict when the file does
    not exist or cannot be read.
    """
    global _COLUMN_MAP_CACHE
    try:
        stat = COLUMN_MAP_FILE.stat()
    except OSError:
        return {}
    cache_key = (stat.st_mtime_ns, stat.st_size)
    if _COLUMN_MAP_CACHE and _COLUMN_MAP_CACHE[0] == cache_key:
        return _COLUMN_MAP_CACHE[1]

    mapping: dict[str, str] = {}
    try:
        with COLUMN_MAP_FILE.open(encoding="utf-8-sig", newline="") as handle:
            for row in csv.reader(handle):
                if len(row) < 2:
                    continue
                header, output_name = row[0].strip(), row[1].strip()
                if not header or not output_name or header.startswith("#"):
                    continue
                if header.lower() == "header":
                    continue
                mapping[_canonical_header(header)] = output_name
    except (OSError, csv.Error, UnicodeDecodeError):
        return {}
    _COLUMN_MAP_CACHE = (cache_key, mapping)
    return mapping


def _map_column_name(name: str) -> str:
    normalized = unicodedata.normalize("NFKC", name).strip()
    key = _canonical_header(normalized)
    # Per-customer interpretation wins: the same label can mean different
    # things depending on which customer issued the document.
    profile = active_profile() or {}
    user_map = _user_column_map()

    def lookup(candidate: str) -> str:
        # Precedence: customer profile → global column_map.csv → built-ins,
        # so new supplier vocabularies can be handled without touching code.
        return (
            profile.get(candidate)
            or user_map.get(candidate)
            or _NORMALIZED_COLUMN_MAP.get(candidate, "")
        )

    mapped = lookup(key)
    if mapped:
        return mapped
    # Try without a parenthetical qualifier, e.g. "مجاني (ملي/سنه)" -> "مجاني"
    base = normalized.split("(", 1)[0].strip()
    if base and base != normalized:
        mapped = lookup(_canonical_header(base))
        if mapped:
            return mapped
    # Drop a currency qualifier, e.g. "اجمالي التكلفه فلس دينار" -> "اجمالي التكلفه"
    stripped = re.sub(r"\s*فلس\s+دينار\s*", " ", key).strip()
    if stripped and stripped != key:
        mapped = lookup(stripped)
        if mapped:
            return mapped
    # Bilingual headers (Circle Co "الكميه Qty.", "الوحدة Unit",
    # "الإجمالي Total Amount"): the mapping keys are single-language while
    # OCR keeps both languages in one label. Retry with each maximal
    # same-script run of the label on its own (Arabic runs first).
    for run in re.findall(
        r"[\u0600-\u06FF][\u0600-\u06FF\s]*|[a-z0-9][a-z0-9\s]*", key
    ):
        run = run.strip()
        if run and run != key:
            mapped = lookup(run)
            if mapped:
                return mapped
    # OCR often garbles this supplier's item-number header while keeping the
    # prefix (رقم السله / رقم السلعه / رقم السعه), so accept any variant.
    if key.startswith("رقم الس"):
        return "item_code"
    return normalized


def _matching_uom(transcription: Transcription) -> str | None:
    # Proforma pages are excluded from the CSVs, so their text must not
    # influence the per-store UOM rule either.
    proforma_pages = set(transcription.proforma_pages or [])
    text = "\n".join(
        page.markdown
        for page in transcription.pages
        if page.index + 1 not in proforma_pages
    ).lower()
    for marker, uom in STORE_UOM_RULES.items():
        if marker in text:
            return uom
    return None


def _apply_store_uom_rule(rows: list[dict[str, str]], uom: str | None) -> None:
    if not uom or not rows:
        return
    existing = next(
        (key for key in rows[0] if key.lower() == "uom"),
        None,
    )
    for row in rows:
        row[existing or "UOM"] = uom


TABLE_LINE_RE = re.compile(r"^\s*\|.*\|\s*$")
SEPARATOR_RE = re.compile(r"^\s*\|[\s:|-]+\|\s*$")


def _align_sub_header(main: list[str], sub: list[str]) -> list[str]:
    """Shift a sub-header row back onto its parent group's columns.

    Some OCR passes emit the sub-header row (e.g. حبة | كرتون under
    الكميات المطلوبة) displaced by a cell, so every sub-heading sits one
    column off: the carton data ends up named as pieces and the real piece
    data becomes an unnamed generic quantity (13C156 co-op orders). Try
    small shifts and keep the one where the sub-headings best fit the main
    row's group spans: a group's sub-headings must start at the group's
    first column, and a single-column group (الحد, الوحدة) should carry no
    sub-heading at all. Ties keep the row exactly as emitted.
    """
    non_empty = [i for i, cell in enumerate(sub) if cell]
    if not non_empty:
        return sub
    spans: list[tuple[int, int]] = []
    for i, cell in enumerate(main):
        if cell:
            if spans:
                spans[-1] = (spans[-1][0], i - 1)
            spans.append((i, len(main) - 1))

    def penalty(shift: int) -> int:
        cols = [i + shift for i in non_empty]
        if any(c < 0 or c >= len(main) for c in cols):
            return 10_000
        score = 0
        for start, end in spans:
            in_span = [c for c in cols if start <= c <= end]
            if not in_span:
                continue
            if start == end:
                score += 1  # lone sub-heading under a single-column group
            elif in_span[0] != start:
                score += 1  # sub-headings must start at the group's first column
        return score

    best_shift, best_score = 0, penalty(0)
    for shift in (-1, 1, -2, 2):
        score = penalty(shift)
        if score < best_score:
            best_shift, best_score = shift, score
    if best_shift == 0:
        return sub
    return [
        sub[i - best_shift] if 0 <= i - best_shift < len(sub) else ""
        for i in range(len(sub))
    ]


def _fix_sub_header_order(main: list[str], sub: list[str]) -> None:
    """Restore the conventional carton-before-piece order in quantity groups.

    The OCR occasionally transposes the two sub-headings of a quantity
    group - page 3 of the Mubarak Kabeer co-op orders reads
    حبة | كرتون under الكميات المطلوبة while pages 1-2 of the same
    document read كرون | حبة. The data cells keep the printed
    (carton-first) positions - 4 cartons x 13.200 cost = the 52.800 sale
    total - so a transposed sub-header would label the carton count as
    pieces and the piece count as cartons. Within each two-column
    quantity group whose sub-headings read pieces-then-cartons, swap
    them back to the conventional order.

    Only left-to-right emissions are corrected: when the OCR emits the
    table mirrored (page 4+ of the same orders start at قيمة المجاني),
    the sub-headings naturally read pieces-then-cartons in cell order
    because every column is mirrored, and the data cells follow the same
    mirrored order - there the pieces-first reading is correct.
    """
    non_empty = [i for i, cell in enumerate(main) if cell]
    if not non_empty or (_map_column_name(main[non_empty[0]] or "") or "").strip().lower() != "serial_no":
        return
    spans: list[tuple[int, int]] = []
    for i, cell in enumerate(main):
        if cell:
            if spans:
                spans[-1] = (spans[-1][0], i - 1)
            spans.append((i, len(main) - 1))
    for start, end in spans:
        if end != start + 1 or end >= len(sub):
            continue
        main_name = (_map_column_name(main[start] or "") or "").strip().lower()
        if main_name not in ("required_quantity", "quantity"):
            continue
        if (_map_column_name(sub[start] or ""), _map_column_name(sub[end] or "")) == (
            "pieces",
            "cartons",
        ):
            sub[start], sub[end] = sub[end], sub[start]


def _combine_header_rows(header_rows: list[list[str]], column_count: int) -> list[str]:
    """Combine one or more header rows into single column names.

    Supports multi-level headings: a main heading that spans several sub-columns
    is carried across the empty cells to its right in the top row, then joined
    with the sub-heading, e.g. الكمية over قطع/كراتين becomes
    quantity_pieces / quantity_cartons.
    """
    if len(header_rows) == 2:
        header_rows = [
            header_rows[0],
            _align_sub_header(header_rows[0], header_rows[1]),
        ]
        _fix_sub_header_order(header_rows[0], header_rows[1])
    names: list[str] = []
    seen: dict[str, int] = {}
    carried = ""
    for i in range(column_count):
        parts: list[str] = []
        for level, row in enumerate(header_rows):
            cell = row[i] if i < len(row) else ""
            if level == 0:
                # Top-row headings span rightwards over empty cells.
                if cell:
                    carried = cell
                cell = carried
            if cell:
                parts.append(_map_column_name(cell))
        name = "_".join(dict.fromkeys(p for p in parts if p))
        if not name:
            name = f"column_{i + 1}"
        if name in seen:
            seen[name] += 1
            name = f"{name}_{seen[name]}"
        else:
            seen[name] = 1
        names.append(name)
    return names


def _markdown_table_rows(
    markdown: str, header_carry: dict | None = None
) -> list[dict[str, str]] | None:
    """Parse every markdown table on the page into dict rows, independently.

    A page can hold several unrelated tables (date/time stamp, order info,
    the item table, footer totals). Parsing them as one table would take the
    first table's header for everything and mislabel all later rows, so each
    contiguous table block is parsed with its own header. Callers filter out
    non-item rows afterwards.

    When ``header_carry`` (a dict) is given, the header of the last
    multi-row table is remembered across calls: multi-page documents often
    repeat an item table on later pages without its header row, and those
    continuation rows reuse the remembered header so they keep their column
    labels instead of falling back to generic ``column_N`` names.
    """
    lines = markdown.splitlines()
    rows: list[dict[str, str]] = []
    for start, end in _table_blocks(lines):
        parsed_tables = _parse_table_block(lines[start : end + 1])
        if not parsed_tables:
            continue
        for header_rows, body_cells in parsed_tables:
            if not body_cells:
                continue
            if header_rows:
                column_count = max(len(row) for row in header_rows)
                header = _combine_header_rows(header_rows, column_count)
                if header_carry is not None and len(body_cells) >= 3:
                    header_carry["header"] = header
            else:
                # Continuation of a table started on an earlier page: reuse
                # the last remembered header, if any.
                header = list((header_carry or {}).get("header") or [])
            for cells in body_cells:
                if not header_rows and header and len(cells) != len(header):
                    # The carried header's names are applied by position, so
                    # a continuation row that lost (or gained) cells — OCR
                    # often skips columns that are empty for that row — would
                    # shift every later cell into the wrong column. Re-align
                    # by content before building the dict.
                    cells = _align_continuation_row(cells, header)
                rows.append(
                    {
                        (header[i] if i < len(header) and header[i] else f"column_{i + 1}"): (
                            cells[i] if i < len(cells) else ""
                        )
                        for i in range(max(len(header), len(cells)))
                    }
                )
    return rows or None


# Content anchors used to re-align a headerless continuation row whose cell
# count no longer matches the carried header.
_ALIGN_BARCODE_RE = re.compile(r"^\d{12,14}$")
_ALIGN_SERIAL_RE = re.compile(r"^\d{1,4}$")
_ALIGN_ITEM_CODE_RE = re.compile(r"^\d{3,12}$")
_ALIGN_MIN_DESCRIPTION_LETTERS = 4


def _align_continuation_row(cells: list[str], header: list[str]) -> list[str]:
    """Re-align a continuation row whose cell count drifted from its header.

    When a table continues on a later page without repeating its header, the
    OCR often omits the columns that are empty for that row (Nesto PO
    4533564231: ``S``/``St.Bin``/``Vendor Ref.`` are blank on the page-2
    item, so the row arrives with 13 cells against a 16-name carried header
    and positional mapping shifts every later cell into the wrong column).

    Anchor the unambiguous cells onto their carried header positions — a
    12-14 digit run is the barcode, the cell with the most letters is the
    description, a small leading integer is the serial number and a bare
    digit run before the description is the item code — then distribute the
    remaining cells over the remaining header slots in order, split around
    the description/barcode anchors. Falls back to the positional layout
    when an anchor cannot be found (e.g. totals rows such as
    ``Item Count: 20``).
    """
    if len(header) < 3 or len(cells) >= len(header):
        return cells
    stripped = [(cell or "").strip() for cell in cells]
    roles: dict[str, int] = {}
    for idx, name in enumerate(header):
        key = (_map_column_name(name or "") or "").strip().lower()
        if key in ("barcode", "description", "item", "items", "serial_no", "item_code"):
            roles.setdefault(
                "description" if key in ("item", "items") else key, idx
            )
    if "barcode" not in roles or "description" not in roles:
        return cells

    aligned = [""] * len(header)
    used = [False] * len(cells)

    def place(cell_idx: int, header_idx: int) -> None:
        aligned[header_idx] = stripped[cell_idx]
        used[cell_idx] = True

    # Barcode: a 12-14 digit run is unambiguous.
    barcode_cell = next(
        (i for i, value in enumerate(stripped) if _ALIGN_BARCODE_RE.fullmatch(value)),
        None,
    )
    if barcode_cell is None:
        return cells
    place(barcode_cell, roles["barcode"])

    # Description: the cell with the most letters.
    def letters(text: str) -> int:
        return sum(1 for ch in text if ch.isalpha())

    desc_cell = max(
        (
            i
            for i, value in enumerate(stripped)
            if not used[i] and letters(value) >= _ALIGN_MIN_DESCRIPTION_LETTERS
        ),
        key=lambda i: letters(stripped[i]),
        default=None,
    )
    if desc_cell is None:
        return cells
    place(desc_cell, roles["description"])

    desc_idx = roles["description"]
    barcode_idx = roles["barcode"]
    first_anchor = min(desc_cell, barcode_cell)
    last_anchor = max(desc_cell, barcode_cell)
    first_slot = min(desc_idx, barcode_idx)
    last_slot = max(desc_idx, barcode_idx)

    # Serial number: a small integer before the description anchor.
    if 0 <= roles.get("serial_no", -1) < first_slot:
        serial_cell = next(
            (
                i
                for i, value in enumerate(stripped[:first_anchor])
                if not used[i] and _ALIGN_SERIAL_RE.fullmatch(value)
            ),
            None,
        )
        if serial_cell is not None:
            place(serial_cell, roles["serial_no"])
    # Item code: a bare digit run before the description anchor.
    if 0 <= roles.get("item_code", -1) < first_slot:
        item_cell = next(
            (
                i
                for i, value in enumerate(stripped[:first_anchor])
                if not used[i] and _ALIGN_ITEM_CODE_RE.fullmatch(value)
            ),
            None,
        )
        if item_cell is not None:
            place(item_cell, roles["item_code"])

    # Distribute the remaining cells over the remaining header slots in
    # order, keeping each cell on its own side of the description/barcode
    # anchors: cells before the first anchor fill the slots before the
    # first anchor's column, cells between the anchors fill the slots
    # between the anchor columns, and cells after the last anchor fill the
    # slots after the last anchor's column.
    for cell_range, slot_range in (
        (range(0, first_anchor), range(0, first_slot)),
        (range(first_anchor + 1, last_anchor), range(first_slot + 1, last_slot)),
        (range(last_anchor + 1, len(cells)), range(last_slot + 1, len(header))),
    ):
        free_cells = [i for i in cell_range if not used[i]]
        free_slots = [i for i in slot_range if not aligned[i]]
        for cell_idx, slot_idx in zip(free_cells, free_slots):
            aligned[slot_idx] = stripped[cell_idx]
            used[cell_idx] = True
    if not all(used):
        # A leftover cell means the anchors do not explain the row's shape;
        # keep the positional layout rather than dropping data silently.
        return cells
    return aligned


# --- Document-level layout consensus ----------------------------------------
# The printed layout is identical on every page of a PO, but a single OCR
# pass can drop or transpose cells: a lost اجمالي بيع header cell shifts the
# item-code/barcode/description cells by one column, a transposed
# حبة | كرتون sub-header swaps the case/piece quantities, a misspelled
# كرون sub-header leaves the case quantity unmapped. The majority column
# order across the document's pages is therefore the best estimate of the
# true printed layout: pages whose parsed columns deviate from it are
# flagged as suspect and their rows are re-aligned to it.

_MONEY_RE = re.compile(r"\d{1,6}[.,]\d{1,3}")

_ITEM_KEY_HINTS = (
    "barcode",
    "item_code",
    "description",
    "supplier_ref",
    "item",
    "items",
)


def _count_letters(text: str) -> int:
    return sum(1 for ch in text if ch.isalpha())


def _item_table_signature(rows: list[dict[str, str]]) -> tuple[str, ...] | None:
    """Column order of the page's item table (first item-like row's keys)."""
    for row in rows:
        keys = tuple(row.keys())
        if len(keys) >= 6 and any(key in _ITEM_KEY_HINTS for key in keys):
            return keys
    return None


def _layout_consensus(
    page_tables: list[tuple[int, list[dict[str, str]]]],
) -> tuple[tuple[str, ...] | None, dict[int, tuple[str, ...]]]:
    """Pick the most common item-table column set across the document.

    Returns (consensus, per-page signatures). Comparison is
    order-insensitive: some OCR passes emit the same physical table
    right-to-left (the Mubarak Kabeer co-op pages 4+ read
    free_goods_value...serial_no while pages 1-3 read
    serial_no...free_goods_value), which changes the key order but not
    the layout. The consensus is None when fewer than two pages share a
    column set (nothing to compare against). The returned tuple is the
    most common exact signature within the majority set, for positional
    name repair.
    """
    signatures: dict[tuple[str, ...], list[int]] = {}
    for page_number, table_rows in page_tables:
        sig = _item_table_signature(table_rows)
        if sig:
            signatures.setdefault(sig, []).append(page_number)
    if not signatures:
        return None, {}
    per_page = {p: sig for sig, pnos in signatures.items() for p in pnos}
    set_pages: dict[frozenset[str], list[int]] = {}
    for sig, pnos in signatures.items():
        set_pages.setdefault(frozenset(sig), []).extend(pnos)
    consensus_set = max(
        set_pages, key=lambda s: (len(set_pages[s]), -min(set_pages[s]))
    )
    if len(set_pages[consensus_set]) < 2:
        return None, per_page
    candidates = [sig for sig in signatures if frozenset(sig) == consensus_set]
    consensus = max(
        candidates, key=lambda sig: (len(signatures[sig]), -min(signatures[sig]))
    )
    return consensus, per_page


def _realign_row_names(row: dict[str, str], consensus: tuple[str, ...]) -> bool:
    """Rename a row's columns positionally onto the consensus layout.

    When the OCR transposes sub-header words (حبة | كرتون instead of the
    conventional كرتون | حبة) or misspells one (كرون), the parsed column
    NAMES deviate while the data cells stay in the true (consensus)
    positions - the row's own money arithmetic (4 cartons x 13.200 =
    52.800 sale total) confirms the cells never moved. Renaming by
    position restores the shared layout; a row that disagrees with the
    consensus on half its columns is too different for a positional
    rename and is left untouched.
    """
    keys = tuple(row.keys())
    if len(keys) != len(consensus) or keys == consensus:
        return False
    # The consensus signature may be oriented right-to-left while this
    # row's page parsed left-to-right (or vice versa); compare against
    # both orientations and keep the better match.
    best_ref, best_agreement = consensus, -1
    for ref in (consensus, tuple(reversed(consensus))):
        agreement = sum(1 for a, b in zip(keys, ref) if a == b)
        if agreement > best_agreement:
            best_ref, best_agreement = ref, agreement
    if best_agreement < len(consensus) / 2:
        return False
    realigned = {name: row[old] for name, old in zip(best_ref, keys)}
    row.clear()
    row.update(realigned)
    return True


def _repair_shifted_anchors(row: dict[str, str]) -> str | None:
    """Re-anchor a row whose item-code/barcode/description cells slid.

    Two OCR failure shapes are repaired, both detected by content:
    - Every data cell survived but the header lost a cell (the اجمالي بيع
      sale-total column): the item code sits in the barcode column, the
      barcode digits in the description column and the description text
      one column further right. The three are rotated back by their
      unambiguous shapes (12-14 digit barcode, lettered description,
      bare digit-run item code).
    - The barcode digits themselves were dropped by the OCR: the item
      code again lands in the barcode column and a sale total in the
      item-code column. The pair is swapped back and the barcode left
      empty for the PDF text-layer rescue to refill.
    """
    barcode = (row.get("barcode") or "").strip()
    if not barcode or _ALIGN_BARCODE_RE.fullmatch(barcode):
        return None
    item_code = (row.get("item_code") or "").strip()
    desc_key = next((k for k in ("description", "item", "items") if k in row), None)
    donor_key = next(
        (
            key
            for key, value in row.items()
            if key != "barcode" and _ALIGN_BARCODE_RE.fullmatch((value or "").strip())
        ),
        None,
    )
    if donor_key and _ALIGN_ITEM_CODE_RE.fullmatch(barcode):
        new_barcode = (row[donor_key] or "").strip()
        used = {"barcode", "item_code", donor_key}
        desc_source, best_letters = None, 0
        for key, value in row.items():
            if key in used or key == "page":
                continue
            if (count := _count_letters(value or "")) > best_letters:
                desc_source, best_letters = key, count
        new_description = (
            (row[desc_source] or "").strip()
            if desc_source and best_letters >= _ALIGN_MIN_DESCRIPTION_LETTERS
            else (row.get(desc_key) or "").strip() if desc_key else ""
        )
        row["barcode"] = new_barcode
        row["item_code"] = barcode
        if desc_key:
            row[desc_key] = new_description
        if donor_key not in ("barcode", "item_code", desc_key):
            row[donor_key] = ""
        if desc_source and desc_source not in ("barcode", "item_code", desc_key):
            row[desc_source] = ""
        return "shifted item-code/barcode/description cells re-anchored by content"
    if _ALIGN_ITEM_CODE_RE.fullmatch(barcode) and (
        not item_code or _MONEY_RE.fullmatch(item_code)
    ):
        row["item_code"] = barcode
        row["barcode"] = ""
        return (
            "barcode digits missing from the OCR; item code recovered from "
            "the barcode column (the text-layer rescue may refill the barcode)"
        )
    return None


_TWO_MONEY_RE = re.compile(r"^(\d+\.\d{1,3})\s+(\d+\.\d{1,3})$")


def _absorb_split_description(row: dict[str, str]) -> str | None:
    """Merge an OCR-split description cell back and re-seat the shifted values.

    Circle Co 235908 page 1: the printed description carries English and
    Arabic in one cell, but the OCR emitted them as two cells, so every
    value from the UOM cell on sits one column right of its header — the
    uom column holds Arabic description text, the next column the UOM
    word itself, the ordered-quantity column the Unit Qty value and the
    U-Net price column the Disc% percentage. Detected by content: a pure
    UOM word sitting to the right of the uom column while the uom column
    itself holds non-UOM text. The fragments are merged back into the
    description and every later value slides left into its proper
    column; a trailing cell that holds two money amounts (the OCR also
    merged U-Net Cost and Total into one cell there) is split back.
    """
    keys = list(row.keys())
    if "uom" not in row or "description" not in row:
        return None
    u = keys.index("uom")
    uom_value = (row.get("uom") or "").strip()
    if not uom_value or _UOM_WORD_RE.fullmatch(uom_value):
        return None
    if not _count_letters(uom_value):
        return None
    j = next(
        (
            i
            for i in range(u + 1, len(keys))
            if _UOM_WORD_RE.fullmatch((row[keys[i]] or "").strip())
        ),
        None,
    )
    if j is None or j - u > 3:
        return None
    fragments = [(row[keys[k]] or "").strip() for k in range(u, j)]
    if any(not _count_letters(fragment) for fragment in fragments):
        return None
    row["description"] = " ".join(
        part
        for part in [(row.get("description") or "").strip(), *fragments]
        if part
    )
    uom_word = (row[keys[j]] or "").strip()
    for k in range(u, j):
        row[keys[k]] = ""
    row["uom"] = uom_word
    for k in range(j, len(keys) - 1):
        row[keys[k]] = row[keys[k + 1]]
    row[keys[-1]] = ""
    _split_merged_money_cell(row)
    return "OCR-split description cell merged back; shifted values re-seated"


def _split_merged_money_cell(row: dict[str, str]) -> None:
    """Split a cell holding two KWD amounts (price + line total)."""
    for key, value in row.items():
        match = _TWO_MONEY_RE.match((value or "").strip())
        if not match:
            continue
        first, second = match.group(1), match.group(2)
        # The line total is the unit price times a positive quantity, so
        # it is the larger of the pair in these LTR-emitted tables.
        if float(second) >= float(first):
            price_token, total_token = first, second
        else:
            price_token, total_token = second, first
        row[key] = price_token
        target = next(
            (
                name
                for name in ("total", "total_amount")
                if not (row.get(name) or "").strip()
            ),
            None,
        )
        if target is None:
            target = "total_amount"
            row.setdefault(target, "")
        row[target] = total_token
        return


# Fixed schemas requested by the user.
ITEM_COLUMNS = [
    "page",
    "line",
    "barcode",
    "item_code",
    "description",
    "case_quantity",
    "piece_quantity",
    "price",
    "total_amount",
]

HEADER_COLUMNS = [
    "internal_customer_code",
    "branch_code",
    "order_number",
    "order_date",
    "delivery_date",
    "discount_free_of_cost_instructions",
]

# Parsed table column names (after Arabic mapping and multi-level header
# combining) that may feed each fixed item column, in priority order.
# Descriptions that are pure totals labels — never real items.
_TOTALS_LABELS = {
    "الاجمالي",
    "اجمالي",
    "المجموع",
    "مجموع",
    "total",
    "grand total",
    "subtotal",
}

ITEM_COLUMN_SOURCES = {
    "barcode": ["barcode"],
    "item_code": ["item_code", "supplier_ref"],
    "description": ["description", "item", "items"],
    "case_quantity": [
        "required_quantity_cartons",
        "quantity_cartons",
        "cartons",
        "cases",
        "cartons_count",
        # A customer profile may map a label straight to the CSV column
        # name; accept it as a last-resort source.
        "case_quantity",
    ],
    "piece_quantity": [
        "required_quantity_pieces",
        "quantity_pieces",
        "pieces",
        "piece_quantity",
    ],
    "price": ["selling_price", "unit_price", "base_selling_price", "price"],
    "total_amount": [
        "purchase_total",
        "total_amount",
        "total",
        "sales_total",
        "total_cost",
        "gross_total",  # City Hypermarket "Gross Amount Discount" line total
    ],
}


# A cell whose whole value is one of these tokens is the UOM column's
# data cell, even when the scanned header labels are shifted or dropped.
_UOM_WORD_RE = re.compile(
    r"(?:كرتون|كرون|كراتين|كرتونة|حبة|قطعة|قطع|cartons?|cases?|pck\.?|pcs?\.?|pieces?|each)",
    re.IGNORECASE,
)


# Unit words inside a "<n> <unit>" cell (Tawseel "Qty by Unit": "1 Carton",
# "12 Piece"): the word decides whether the number is a case or piece count.
_CASE_UNIT_RE = re.compile(
    r"cartons?|cases?|ctn|pck\.?|كرتون|كرون|كراتين|خرائن|خزائن",
    re.IGNORECASE,
)
_PIECE_UNIT_RE = re.compile(
    r"pieces?|pcs?\.?|pc\b|each|\bea\b|حبة|قطعة|قطع",
    re.IGNORECASE,
)
_QTY_BY_UNIT_RE = re.compile(
    r"\s*([\d.,]+)\s*([A-Za-z\u0600-\u06FF][^\d]*)"
)


# Column-name prefixes that already have an interpretation (or are reserved
# identifiers); the unnamed-cell recovery below only scans keys outside them.
_RECOVERY_RESERVED_PREFIXES = (
    "required_quantity", "quantity", "qty_by_unit", "selling", "unit_price", "price",
    "total", "purchase", "sales", "cartons", "cases", "pieces", "loose",
    "ordered", "barcode", "item_code", "supplier_ref",
    "description", "serial_no", "uom", "page", "line",
)


def _has_digit(text: str) -> bool:
    return any(ch.isdigit() for ch in text)


def _max_digit_run(text: str) -> int:
    return max((len(run) for run in re.findall(r"\d+", text)), default=0)


def _nonzero_amount(text: str) -> bool:
    """True when the cell holds a number other than zero."""
    value = (text or "").replace(",", "").strip()
    return bool(re.fullmatch(r"\d+(?:\.\d+)?", value)) and float(value) != 0.0


def _numeric_value(text: str) -> float | None:
    """The cell's number as a float, or None when it is not purely numeric."""
    value = (text or "").replace(",", "").strip()
    if re.fullmatch(r"\d+(?:\.\d+)?", value):
        return float(value)
    return None


def _sell_math_quantity(
    row: dict[str, str], keys: list[str], uom_idx: int | None
) -> float | None:
    """Ordered cartons implied by the sell side of the line.

    pieces = sell total / unit sell price, then cartons = pieces / pack.
    Returns None unless both divisions land on near-integers — garbled cells
    almost never do. The sell total can sit under a garbled header that still
    contains بيع (Jabriya 13C142 "سعر بيع البية" holding the line sell
    total), and on reversed layouts the unit sell price is the cell right
    before it (ت_2). The pack size is the numeric cell before the UOM word.
    """
    totals: list[tuple[int, float]] = []
    prices: list[float] = []
    for idx, key in enumerate(keys):
        if key == "page":
            continue
        number = _numeric_value(row[key])
        if not number:
            continue
        if key == "sales_total" or "بيع" in key:
            totals.append((idx, number))
            if "سعر" in key:
                prices.append(number)
    if not totals:
        return None
    pack_num = None
    if uom_idx is not None and uom_idx > 0:
        pack_num = _numeric_value(row[keys[uom_idx - 1]])
    if not pack_num:
        # The UOM word may not survive the OCR or the translation pass
        # (كرتون → "Box"), leaving no cell to anchor the adjacency lookup.
        # The mapped uom column itself (pack size on these layouts) is the
        # fallback anchor.
        pack_num = _numeric_value(row.get("uom") or "")
    if not pack_num:
        return None
    for t_idx, t_num in totals:
        candidates = list(prices)
        if t_idx > 0:
            before = _numeric_value(row[keys[t_idx - 1]])
            if before:
                candidates.append(before)
        for p_num in candidates:
            if p_num == t_num:
                continue
            pieces = t_num / p_num
            if pieces <= 0 or abs(pieces - round(pieces)) > 0.02:
                continue
            qty = pieces / pack_num
            if qty > 0 and abs(qty - round(qty)) <= 0.02:
                return float(round(qty))
    return None


def _pick(row: dict[str, str], names: list[str]) -> str:
    """First non-empty value in row among the candidate column names."""
    lowered = {key.lower(): (value or "").strip() for key, value in row.items()}
    for name in names:
        value = lowered.get(name, "")
        if value:
            return value
    return ""


def _pick_loose(row: dict[str, str], names: list[str]) -> str:
    """_pick, but also match column names merged behind a banner cell.

    When the OCR fuses the document banner row with the item table's
    header (J1 page-1 style), every column name arrives prefixed, e.g.
    ``Branch 05 ... Page 3 of 3_Ordered Pack``. An exact match is tried
    first, then any key ending at a word boundary with the candidate.
    """
    lowered = {key.lower(): (value or "").strip() for key, value in row.items()}
    for name in names:
        value = lowered.get(name, "")
        if value:
            return value
    for key, value in lowered.items():
        if not value:
            continue
        for name in names:
            if key.endswith("_" + name) or key.endswith(" " + name):
                return value
    return ""


# Look-alike characters an embedded OCR text layer uses in place of
# barcode digits (13C173: 62810066',l1047, 0628'1006603',127).
_EAN_LOOKALIKE_MAP = str.maketrans(
    {
        "l": "1", "I": "1", "i": "1", "|": "1",
        "O": "0", "o": "0", "D": "0", "Q": "0",
        "S": "5", "s": "5",
        "B": "8", "b": "8",
        "Z": "2", "z": "2",
        "g": "9",
        "G": "6",
        "T": "7", "t": "7",
    }
)


def _ean_token_value(token: str) -> str:
    """Barcode digits from one text-layer token, or ``"" `` when not one.

    Map look-alike letters to digits, drop every other stray character,
    and accept the result only when it lands in EAN/ITF length range
    (12-14 digits) with at least ten real digit characters in the token,
    so prices, dates, phone numbers and item codes never qualify.
    """
    cleaned = "".join(
        ch for ch in token.translate(_EAN_LOOKALIKE_MAP) if ch.isdigit()
    )
    if not 12 <= len(cleaned) <= 14:
        return ""
    if sum(ch.isdigit() for ch in token) < 10:
        return ""
    return cleaned


def _find_code_token(
    tokens: list[str], code: str, start: int
) -> tuple[int, int] | None:
    """First position at/after ``start`` where ``code`` appears as a
    standalone token, or as two adjacent digit tokens the layer split
    (``7 632``). Returns (token index, tokens consumed) or None."""
    i = start
    while i < len(tokens):
        token = tokens[i]
        if token.isdigit():
            if token == code:
                return i, 1
            nxt = tokens[i + 1] if i + 1 < len(tokens) else ""
            if nxt.isdigit() and token + nxt == code:
                return i, 2
        i += 1
    return None


def _text_layer_barcodes(
    transcription: Transcription, rows: list[dict[str, str]]
) -> dict[str, dict[str, str]]:
    """Per page: item code -> barcode recovered from the PDF text layer.

    Barcodes are printed inside the item-name cell, so in the text layer
    each row's barcode-shaped tokens directly follow its item code.
    Anchor every row's item code to its position in the token stream (in
    table order, stitching codes the layer split across two tokens) and
    give each anchored row the last token of the first barcode-shaped
    run after it -- the same last-value rule used for barcodes embedded
    in the description. Rows whose item code the layer mangled beyond
    recognition are left untouched rather than risk a wrong barcode.
    """
    layer = transcription.text_layer
    if not layer:
        return {}
    result: dict[str, dict[str, str]] = {}
    for page_number in sorted(
        {row.get("page", "") for row in rows}, key=_page_sort_key
    ):
        try:
            page_index = int(page_number) - 1
        except (TypeError, ValueError):
            continue
        if page_index < 0 or page_index >= len(layer):
            continue
        tokens = (layer[page_index] or "").split()
        page_codes = [
            (row.get("item_code") or "").strip()
            for row in rows
            if row.get("page") == page_number
        ]
        page_codes = [code for code in page_codes if code]
        if len(tokens) < 6 or not page_codes:
            continue
        # Anchor each item code to its token position. The layer's own
        # OCR mangles or drops some codes entirely (13C173 page 1 has no
        # 0258 token at all), so scan forward for the earliest findable
        # remaining code instead of requiring them in strict sequence:
        # whatever cannot be found is skipped and its row simply gets no
        # text-layer barcode.
        anchors: dict[int, int] = {}
        scan_from = 0
        pointer = 0
        while pointer < len(page_codes):
            best = None
            for code_at in range(pointer, len(page_codes)):
                found = _find_code_token(
                    tokens, page_codes[code_at], scan_from
                )
                if found is not None and (best is None or found[0] < best[0]):
                    best = (found[0], code_at, found[1])
            if best is None:
                break
            token_at, code_at, advance = best
            anchors[code_at] = token_at
            pointer = code_at + 1
            scan_from = token_at + advance
        if not anchors:
            continue
        ean_tokens = [
            (i, value)
            for i, token in enumerate(tokens)
            if (value := _ean_token_value(token))
        ]
        mapping: dict[str, str] = {}
        anchor_items = sorted(anchors.items())
        for position, (code_at, start) in enumerate(anchor_items):
            end = (
                anchor_items[position + 1][1]
                if position + 1 < len(anchor_items)
                else len(tokens)
            )
            run: list[str] = []
            previous_at = None
            for token_at, value in ean_tokens:
                if token_at >= end:
                    break
                if token_at <= start:
                    continue
                if previous_at is not None and token_at - previous_at > 1:
                    break
                run.append(value)
                previous_at = token_at
            if run:
                mapping[page_codes[code_at]] = run[-1]
        if mapping:
            result[page_number] = mapping
    return result


def _build_items_csv(
    transcription: Transcription, warnings: list[str] | None = None
) -> str:
    """Items-CSV conversion body (runs under the customer profile context)."""
    rows: list[dict[str, str]] = []
    # Proforma rule: pages headed طلب تزويد are supply requests, not
    # purchase orders — their rows must never reach the items CSV.
    proforma_pages = set(transcription.proforma_pages or [])
    # Pages often continue the item table without repeating its header row;
    # carry the last multi-row header across pages so those rows stay keyed.
    header_carry: dict = {}
    page_tables: list[tuple[int, list[dict[str, str]]]] = []
    for page in transcription.pages:
        if page.index + 1 in proforma_pages:
            continue
        page_tables.append(
            (page.index + 1, _markdown_table_rows(page.markdown, header_carry) or [])
        )

    # The document's majority item-table layout is the best estimate of the
    # true printed layout; pages deviating from it are flagged as suspect
    # and their rows re-aligned (see _layout_consensus).
    consensus, per_page = _layout_consensus(page_tables)
    consensus_set = frozenset(consensus) if consensus else None
    suspect_pages = {
        p
        for p, sig in per_page.items()
        if consensus_set and frozenset(sig) != consensus_set
    }

    page_notes: dict[int, list[str]] = {}
    unrecoverable: dict[str, list[str]] = {}
    for page_number, table_rows in page_tables:
        # Content-based repairs run on suspect pages (and everywhere when
        # no majority layout exists); consensus-conforming pages are
        # trusted as parsed.
        apply_repairs = consensus is None or page_number in suspect_pages
        notes: list[str] = []
        for row in table_rows:
            if (
                apply_repairs
                and len(row) >= 6
                and any(key in row for key in _ITEM_KEY_HINTS)
            ):
                if consensus and _realign_row_names(row, consensus):
                    notes.append("columns renamed to the majority layout")
                note = _repair_shifted_anchors(row)
                if note:
                    notes.append(note)
                    logger.info("page %d: %s", page_number, note)
                note = _absorb_split_description(row)
                if note:
                    notes.append(note)
                    logger.info("page %d: %s", page_number, note)
            row["page"] = str(page_number)
        page_notes[page_number] = notes
        rows.extend(table_rows)

    for page_number in sorted(suspect_pages):
        sig = per_page[page_number]
        parts = []
        missing = [name for name in consensus if name not in sig]
        extra = [name for name in sig if name not in consensus]
        if missing:
            parts.append(f"missing column(s) {', '.join(missing)}")
        if extra:
            parts.append(f"extra column(s) {', '.join(extra)}")
        if not parts:
            parts.append("columns in a different arrangement")
        applied = sorted(set(page_notes.get(page_number, [])))
        suffix = f"; {'; '.join(applied)}" if applied else ""
        warning = (
            f"page {page_number}: table layout differs from the document's "
            f"majority layout ({'; '.join(parts)}){suffix}"
        )
        logger.warning(warning)
        if warnings is not None:
            warnings.append(warning)

    translations = transcription.translations or {}
    row_translations = translations.get("rows", [])
    if row_translations:
        # The English translation does not preserve the EANs printed inside
        # the Arabic item-name cell (13C173: "كوفورت الازرق ... 6281006611078"
        # → "Comfort Blue 3x2L 5%"). Stash the raw text so barcode
        # extraction can still read it after the overwrite.
        for row in rows:
            desc = (row.get("description") or "").strip()
            if desc and re.search(r"\d{8,}", desc):
                row["_raw_description"] = desc
        by_index = {
            entry.get("row"): entry.get("values", {})
            for entry in row_translations
            if isinstance(entry, dict)
        }
        for index, row in enumerate(rows):
            for column, english in by_index.get(index, {}).items():
                if column in row and isinstance(english, str) and english.strip():
                    row[column] = english

    # Some Arabic suppliers print the barcode on a continuation row
    # beneath the item row (13C108 style): only the description column
    # is filled, with the bare EAN. Fold it into the item above it.
    # (Done after translations so their row indices stay aligned.)
    merged: list[dict[str, str]] = []
    for row in rows:
        desc = (row.get("description") or "").strip()
        other_values = [
            value for key, value in row.items()
            if key.lower() not in ("description", "page")
            and not key.startswith("_")
            and (value or "").strip()
        ]
        if (
            desc.isdigit()
            and 12 <= len(desc) <= 14
            and not other_values
            and merged
        ):
            previous = merged[-1]
            if not (previous.get("barcode") or "").strip():
                previous["barcode"] = desc
            continue
        merged.append(row)
    rows = merged

    # Barcode digits that only the PDF text layer still holds (the OCR
    # pass dropped every EAN from the item-name cells). Computed once per
    # page from the row order the conversion is about to emit.
    page_text_barcodes = _text_layer_barcodes(transcription, rows)

    uom_rule = _matching_uom(transcription)
    items_by_page: dict[str, list[tuple[dict[str, str], str]]] = {}
    for page_number in sorted({row.get("page", "") for row in rows}, key=_page_sort_key):
        for row in rows:
            if row.get("page", "") != page_number:
                continue
            item = {column: "" for column in ITEM_COLUMNS}
            item["page"] = page_number
            line_hint = ""
            for column, sources in ITEM_COLUMN_SOURCES.items():
                item[column] = _pick(row, sources)

            # Scanned co-op tables (Jahra 13C117) shift or drop header
            # labels while the data cells keep the true layout
            # [..., qty, كرتون, pack, description, item code, ...]. Anchor
            # on the UOM word cell and read the quantity by adjacency: the
            # numeric cell before it is the ordered carton count. Only fall
            # back to adjacency when the row carries no usable الكمية
            # (quantity) value — on some pages the pack size (الشد) sits
            # right before the UOM cell while the ordered quantity is in a
            # proper الكمية column, so blind adjacency would grab the pack
            # size.
            header_quantity = (
                (row.get("quantity") or "").strip()
                or (row.get("required_quantity") or "").strip()
            )
            keys = list(row.keys())
            uom_idx = next(
                (
                    i
                    for i, key in enumerate(keys)
                    if _UOM_WORD_RE.fullmatch((row[key] or "").strip())
                ),
                None,
            )
            # 13C117 page-13 style rows: OCR split the unit-price cell, so
            # every value from the pack column on sits one cell to the right
            # of its header — the uom column holds the pack size, the
            # quantity column the UOM word, the description column the
            # quantity, the item-code column the description text and the
            # line-number column the item code. Reassign those directly.
            shifted_row = bool(
                re.fullmatch(r"\d+(?:[.,]\d+)?", (row.get("uom") or "").strip())
                and _UOM_WORD_RE.fullmatch((row.get("quantity") or "").strip())
            )
            if shifted_row:
                match = re.match(r"\d+", (row.get("description") or "").strip())
                if match and not item["piece_quantity"].strip():
                    item["case_quantity"] = match.group(0)
                if item["item_code"] and ARABIC_RE.search(item["item_code"]):
                    item["description"] = item["item_code"]
                    item["item_code"] = ""
            if (
                uom_idx is not None
                and uom_idx > 0
                and not shifted_row
                and not re.fullmatch(r"\d+(?:[.,]\d+)?", header_quantity)
            ):
                left = (row[keys[uom_idx - 1]] or "").strip()
                if re.fullmatch(r"\d+(?:[.,]\d+)?", left) and not item[
                    "piece_quantity"
                ].strip():
                    current = item["case_quantity"].strip()
                    if not re.fullmatch(r"\d+(?:[.,]\d+)?", current):
                        item["case_quantity"] = left

            # Some layouts embed the item codes inside the description text.
            # Braced style (City Hypermarket): {item_code} {barcode} {reference}.
            if item["description"]:
                braces = re.findall(r"\{(\d+)\}", item["description"])
                if braces:
                    if not item["item_code"]:
                        item["item_code"] = braces[0]
                    if not item["barcode"]:
                        barcode = next(
                            (code for code in braces if len(code) == 13), None
                        )
                        if barcode is None and len(braces) > 1:
                            second = braces[1]
                            if 12 <= len(second) <= 14:
                                barcode = second
                        if barcode:
                            item["barcode"] = barcode
            # Plain style (SALMIYA L.P.O.): the EAN printed at the end of the
            # description text.
            if not item["barcode"] and item["description"]:
                match = re.findall(r"\d{12,14}", item["description"])
                if match:
                    item["barcode"] = match[-1]
            # Shorter EANs (EAN-8/UPC-E, e.g. 13C171 Dove 59092629) also sit
            # at the very end of the description text. Trailing-only so a
            # size or date in the middle is never mistaken for a barcode.
            if not item["barcode"] and item["description"]:
                tail = re.search(r"(\d{8,11})\s*$", item["description"].strip())
                if tail:
                    item["barcode"] = tail.group(1)
            # The translation pass can drop the EANs from the item-name cell
            # entirely (13C173). Re-read them from the untouched
            # pre-translation text stashed above.
            if not item["barcode"]:
                raw_desc = (row.get("_raw_description") or "").strip()
                if raw_desc:
                    match = re.findall(r"\d{12,14}", raw_desc)
                    if match:
                        item["barcode"] = match[-1]
                    else:
                        tail = re.search(r"(\d{8,11})\s*$", raw_desc)
                        if tail:
                            item["barcode"] = tail.group(1)
            # Last resort: the PDF text layer captured at transcription
            # time (13C173 scans where neither the OCR pass nor the
            # translation kept any barcode digits).
            if not item["barcode"]:
                layer_barcode = page_text_barcodes.get(page_number, {}).get(
                    (item["item_code"] or "").strip()
                )
                if layer_barcode:
                    item["barcode"] = layer_barcode
            # Bracketed style (Kabayan): the article code prefixes the
            # description text, e.g. "[AB000119] V P JELLY PURE ORG 250 ML".
            if not item["item_code"] and item["description"]:
                bracket = re.match(r"\s*\[([^\]]+)\]", item["description"])
                if bracket and bracket.group(1).strip():
                    item["item_code"] = bracket.group(1).strip()
            # When the header labels are shifted (13C117 page 1), the item
            # code lands in an unnamed column. Any bare 6-8 digit cell that
            # is not a money column is the supplier item code. Only run this
            # on rows that carry actual item data — header tables such as
            # "صدر بتاريخ | 3/25/2026" would otherwise turn the date into a
            # fake item code.
            # Jabriya 13C142 variant: the OCR shifts the trailing columns so
            # the line number (1-20) lands in the item-code column while the
            # real 6-8 digit code sits in a neighboring column. A short
            # digit-only "item code" is a line number, so the scan runs for
            # those too and the line number is kept for the line column.
            _MONEY_KEYS = {
                "purchase_total", "total_amount", "total", "sales_total",
                "total_cost", "price", "unit_price", "selling_price",
                "base_selling_price", "gross_total",
            }
            item_code_is_line = bool(
                item["item_code"].isdigit() and len(item["item_code"]) <= 4
            )
            if (not item["item_code"] or item_code_is_line) and (
                item["barcode"]
                or _has_digit(
                    item["case_quantity"]
                    + item["piece_quantity"]
                    + item["price"]
                    + item["total_amount"]
                )
            ):
                for key, value in row.items():
                    if (
                        key.lower() in _MONEY_KEYS
                        or key == "page"
                        or key.startswith("_")
                    ):
                        continue
                    value = (value or "").strip()
                    if re.fullmatch(r"\d{6,8}", value):
                        if item_code_is_line:
                            line_hint = item["item_code"]
                        item["item_code"] = value
                        break
                        break
            # Likewise the description can lose its label and end up in an
            # arbitrary column; the longest text cell in the row is it.
            if not item["description"]:
                alpha_values = [
                    (value or "").strip()
                    for key, value in row.items()
                    if key != "page"
                    and value
                    and re.search(r"[A-Za-z\u0600-\u06FF]", value)
                    and not _UOM_WORD_RE.fullmatch(value.strip())
                ]
                if alpha_values:
                    item["description"] = max(alpha_values, key=len)

            # Barcodes are always digits. A text blob in the barcode cell
            # (e.g. a footer note row inside the same table) is not an item.
            if item["barcode"] and re.search(r"[A-Za-z\u0600-\u06FF]", item["barcode"]):
                item["barcode"] = ""
            # Some layouts suffix the barcode with a qualifier
            # (e.g. TSC "6281006874183/40"); keep only the 12-14 digit EAN.
            if item["barcode"] and not item["barcode"].isdigit():
                runs = re.findall(r"\d{12,14}", item["barcode"])
                item["barcode"] = runs[0] if runs else ""
            # Money cells may carry a currency marker inside the value
            # (Kabayan "21.384 د.ك"); keep only the number itself.
            for money_field in ("price", "total_amount"):
                value = item[money_field]
                if value:
                    number = re.search(r"\d+(?:[.,]\d+)*", value)
                    if number:
                        item[money_field] = number.group(0)

            # City Hypermarket (J1) layout: the UOM column holds
            # "CTN:PCS/6" (a carton of 6 pieces), "Ordered Pack" counts the
            # ordered cartons and "Quantity Loose" any non-carton pieces.
            # Per the customer's rule: when the UOM says CTN, Ordered Pack
            # is the case quantity and Quantity Loose the piece quantity.
            # (The page-3 variant merges both headers into one
            # "Ordered Quantity Pack Loose" column that maps to
            # required_quantity; since that UOM is a carton of pieces, the
            # generic block below routes it to the case column via "ctn".)
            if not item["case_quantity"] and not item["piece_quantity"]:
                uom_cell = _pick_loose(row, ["uom"])
                if "ctn" in uom_cell.lower():
                    ordered_pack = _pick_loose(row, ["ordered_pack", "ordered pack"])
                    loose_qty = _pick_loose(row, ["loose_quantity", "quantity loose"])
                    if ordered_pack and _has_digit(ordered_pack):
                        item["case_quantity"] = ordered_pack
                        loose_num = _numeric_value(loose_qty)
                        if loose_num and loose_num > 0:
                            item["piece_quantity"] = loose_qty

            # Tawseel/Unilever layout: a "Qty by Unit" cell holds the ordered
            # amount together with its unit ("1 Carton", "12 Piece"); the unit
            # word decides whether the number is a case or piece quantity.
            qty_by_unit = (row.get("qty_by_unit") or "").strip()
            if qty_by_unit:
                unit_match = _QTY_BY_UNIT_RE.match(qty_by_unit)
                if unit_match and _has_digit(unit_match.group(1)):
                    unit_word = unit_match.group(2).strip()
                    amount = unit_match.group(1).strip().rstrip(",")
                    if _CASE_UNIT_RE.search(unit_word):
                        if not item["case_quantity"]:
                            item["case_quantity"] = amount
                    elif _PIECE_UNIT_RE.search(unit_word):
                        if not item["piece_quantity"]:
                            item["piece_quantity"] = amount

            # A bare quantity column with no case/piece split: the row's own
            # UOM value decides first (CAR=<pack size>, "Carton of N", PCK or
            # Case means cases, EA/Piece means pieces), then the store UOM
            # rule, else cases.
            generic = _pick(row, ["required_quantity", "quantity"])
            uom_value = _pick(row, ["uom"]).lower()
            if generic and not uom_value:
                # Some layouts print the quantity and its UOM in the same
                # cell on adjacent lines (Kabayan "24.000 PCS"): split the
                # trailing UOM off and use it for the case/piece decision.
                combined = re.match(r"\s*([\d.,]+)\s*([A-Za-z\u0600-\u06FF].*)", generic, re.S)
                if combined:
                    generic = combined.group(1).strip().rstrip(",")
                    uom_value = combined.group(2).strip().lower()
            if generic and not _has_digit(generic):
                # The quantity cell holds a UOM word, never a number: the OCR
                # dropped the ordered quantity and the UOM slid into its cell
                # (Abu Halifa page-5 style), or the translation pass rendered
                # the Arabic UOM "كرتون" as "Carton". Drop it here so no UOM
                # word lands in a quantity column; the self-checking rescue
                # below recovers the number from the row's own price × qty
                # arithmetic when possible.
                generic = ""
            if generic:
                uom_is_case = (
                    "car=" in uom_value
                    or "carton" in uom_value
                    or "case" in uom_value
                    or "ctn" in uom_value  # City Hypermarket "CTN:PCS/6"
                    or "كرتون" in uom_value
                    or bool(re.search(r"\bpck\b", uom_value))
                )
                uom_is_piece = bool(
                    re.search(r"\bea(ch)?\b|\bpiece\b|\bpcs\b", uom_value)
                    or "حبة" in uom_value
                    or "قطعة" in uom_value
                )
                if not item["case_quantity"] and not item["piece_quantity"]:
                    if uom_is_case:
                        item["case_quantity"] = generic
                    elif uom_is_piece:
                        item["piece_quantity"] = generic
                    elif uom_rule == "pieces":
                        item["piece_quantity"] = generic
                    else:
                        item["case_quantity"] = generic
                elif not item["case_quantity"] and uom_is_case:
                    # Pieces already known from a total-eaches column while
                    # the ordered quantity is counted in cartons (Drops
                    # "ORD. QTY" with UNIT "Carton of 12").
                    item["case_quantity"] = generic

            # Jabriya co-op orders (13C142): OCR shifts the ordered quantity
            # into a stock/balance (الرصيد) column while the quantity column
            # keeps the UOM word or the pack size, so the picked case
            # quantity is zero or a pack size. A purchase line is
            # self-checking: unit price × quantity = line total, so the
            # ordered quantity is definitionally total ÷ unit price — but
            # only when the ratio is a near-integer (a garbled price almost
            # always yields a non-integer, e.g. the Jahra layout's picked
            # price of 680 with total 218.400). When the math is unusable
            # (garbled price/total) and the quantity column holds no
            # number, fall back to the last non-zero الرصيد cell — on these
            # layouts that is where the ordered cartons hide.
            row_has_uom_word = uom_idx is not None or any(
                _UOM_WORD_RE.fullmatch((value or "").strip())
                for value in row.values()
            )
            # A quantity cell that holds no number is corrupted: either the
            # OCR dropped the value and the UOM word slid in (Abu Halifa
            # page 5), or the translation pass rendered the Arabic UOM
            # "كرتون" as an unrecognized word ("Box"). Such rows stay
            # eligible for the self-checking rescue below even when no UOM
            # word survives, otherwise they would ship with no quantity at
            # all.
            quantity_cell_numeric = bool(
                re.fullmatch(r"\d+(?:[.,]\d+)?", (header_quantity or "").strip())
            )
            rescue_eligible = row_has_uom_word or not quantity_cell_numeric
            price_num = _numeric_value(item["price"])
            total_num = _numeric_value(item["total_amount"])
            expected_qty = (
                total_num / price_num
                if rescue_eligible and price_num and total_num
                else None
            )
            current_qty = _numeric_value(item["case_quantity"])
            qty_confirmed = bool(
                expected_qty is not None
                and current_qty is not None
                and abs(current_qty - expected_qty) <= 0.02
            )
            if not qty_confirmed and rescue_eligible:
                # Cross-validate before touching the quantity. The purchase
                # ratio (total ÷ price) is only evidence when it is a
                # near-integer, and even then a garbled price can produce a
                # clean-looking ratio (Jahra 13C117: price 9.0, total
                # 29160.0, ratio 3240 while the row's quantity and the sell
                # math both say 3). Sell math (pieces = sell total ÷ unit
                # sell price, ÷ pack) is only evidence when a balance cell
                # or the ratio backs it, because pack columns mean different
                # things per supplier. A lone uncorroborated signal never
                # overrides the row's own quantity.
                sell_qty = _sell_math_quantity(row, keys, uom_idx)
                balance_numbers = [
                    _numeric_value((value or "").replace(",", "").strip())
                    for key, value in row.items()
                    if key.startswith("الرصيد") and _nonzero_amount(value)
                ]
                balance_numbers = [n for n in balance_numbers if n is not None]
                near_integer_expected = bool(
                    expected_qty is not None
                    and abs(expected_qty - round(expected_qty)) <= 0.02
                    and round(expected_qty) > 0
                )
                if near_integer_expected:
                    target = float(round(expected_qty))
                    current_ok = bool(
                        current_qty is not None
                        and abs(current_qty - target) <= 0.02
                    )
                    if not current_ok:
                        sell_backs = bool(
                            sell_qty is not None
                            and abs(sell_qty - target) <= 0.02
                        )
                        balance_backs = any(
                            abs(n - target) <= 0.02 for n in balance_numbers
                        )
                        if sell_backs or balance_backs:
                            # Ratio corroborated by an independent signal.
                            item["case_quantity"] = str(round(target))
                        elif sell_qty is not None and any(
                            abs(n - sell_qty) <= 0.02 for n in balance_numbers
                        ):
                            # Ratio uncorroborated but sell math and a
                            # balance cell agree on another value (Jabriya
                            # 13C142: garbled price 15.550 gives a clean
                            # ratio of 10 while sell math and the balance
                            # column both say 15).
                            item["case_quantity"] = str(round(sell_qty))
                        # else keep the row's own quantity (or its UOM word
                        # when the quantity cell holds one — the Jahra
                        # shifted rows stay untouched).
                elif not re.fullmatch(
                    r"\d+(?:[.,]\d+)?", header_quantity
                ):
                    # The math is unusable (garbled price/total): on these
                    # layouts the ordered cartons hide in the last non-zero
                    # الرصيد (stock/balance) cell.
                    balance_values = [
                        (value or "").strip()
                        for key, value in row.items()
                        if key.startswith("الرصيد") and _nonzero_amount(value)
                    ]
                    if balance_values:
                        item["case_quantity"] = balance_values[-1]

            # Seddiq-style rows whose header the OCR replaced with repeats of
            # the pack-size label (عدد): the data cells survive intact but
            # carry generic column_N names, so price/total/quantity all end
            # up unmapped. A purchase line is self-checking: scan the row's
            # unnamed cells for a money-like pair (p, t) whose ratio t ÷ p is
            # a near-integer — that pair is the unit price and line total,
            # and the ratio is the ordered carton count (page 1: 13.200 &
            # 26.400 → 2 cases). Both cells must carry a decimal fraction so
            # bare integers (serials, balances, pack sizes) never qualify.
            if (
                apply_repairs
                and row_has_uom_word
                and not item["case_quantity"].strip()
                and not item["piece_quantity"].strip()
                and not item["price"].strip()
                and not item["total_amount"].strip()
            ):
                reserved = set(ITEM_COLUMN_SOURCES) | {
                    "uom", "page", "line", "barcode", "item_code",
                    "supplier_ref", "description", "item", "items",
                }
                money_cells = [
                    (value or "").replace(",", ".").strip()
                    for key, value in row.items()
                    if key not in reserved
                    and not key.startswith(_RECOVERY_RESERVED_PREFIXES)
                ]
                money_cells = [
                    cell
                    for cell in money_cells
                    if re.fullmatch(r"\d+\.\d{1,3}", cell) and float(cell) > 0
                ]
                for ai, price_cell in enumerate(money_cells):
                    for total_cell in money_cells[ai + 1:]:
                        price_num = float(price_cell)
                        ratio = float(total_cell) / price_num
                        rounded = round(ratio)
                        if 1 <= rounded <= 9999 and abs(ratio - rounded) <= 0.02:
                            item["price"] = price_cell
                            item["total_amount"] = total_cell
                            item["case_quantity"] = str(rounded)
                            break
                        # Right-to-left emission puts the total first.
                        ratio = price_num / float(total_cell)
                        rounded = round(ratio)
                        if 1 <= rounded <= 9999 and abs(ratio - rounded) <= 0.02:
                            item["price"] = total_cell
                            item["total_amount"] = price_cell
                            item["case_quantity"] = str(rounded)
                            break
                    else:
                        continue
                    break

            # Circle Co 235908 pages 2-5: the OCR dropped the Total Amount
            # header and misplaced the U-Gross label two cells right, so the
            # line total lands under a meaningless key and no total-* source
            # fires - and those pages are the document's header majority, so
            # the layout consensus cannot flag them either. A purchase line
            # is self-checking: when the total is empty and exactly one
            # money-like cell matches quantity x net price, that cell is the
            # line total.
            if (
                not item["total_amount"].strip()
                and item["price"].strip()
                and (item["piece_quantity"].strip() or item["case_quantity"].strip())
            ):
                total_price_num = _numeric_value(item["price"])
                total_qty_num = _numeric_value(item["piece_quantity"]) or (
                    _numeric_value(item["case_quantity"])
                )
                if total_price_num and total_qty_num:
                    expected_total = total_qty_num * total_price_num
                    total_tolerance = max(0.02, expected_total * 0.005)
                    total_matches = []
                    for key, value in row.items():
                        text = (value or "").replace(",", "").strip()
                        if (
                            not text
                            or "%" in text
                            or not re.fullmatch(r"\d+(?:\.\d{1,3})?", text)
                        ):
                            continue
                        cell_num = float(text)
                        if cell_num > 0 and abs(cell_num - expected_total) <= total_tolerance:
                            total_matches.append((text, cell_num))
                    if total_matches:
                        # The largest matching cell wins (duplicates share
                        # the same value; a stray equal cell is a coincidence
                        # with no better claim).
                        item["total_amount"] = max(
                            total_matches, key=lambda m: m[1]
                        )[0]
                        logger.info(
                            "page %d: line total %s recovered from qty x price arithmetic",
                            page_number,
                            item["total_amount"],
                        )

            serial = _pick(row, ["serial_no", "sr", "sr_no", "line"])
            if not serial and line_hint:
                serial = line_hint  # line number recovered from the item-code column
            # Some layouts put the item code in a generic "Item" column that
            # maps to serial_no (or serial_no_2 when Seq# already took that
            # name). A long digit-only "serial" is really an item code, not
            # a line number.
            if not item["item_code"]:
                for candidate in (serial, _pick(row, ["serial_no_2"]), _pick(row, ["serial_no_3"])):
                    if candidate.isdigit() and len(candidate) >= 6:
                        item["item_code"] = candidate
                        break

            # Keep only real item rows: drop footer totals tables, notes
            # tables and section headers. Those junk rows never carry a
            # description or a barcode. A real item row must additionally
            # have a numeric barcode/item code or numeric quantity/price
            # data (documents without barcodes still pass).
            if not (item["description"] or item["barcode"]):
                continue
            # Grand-total / summary rows printed inside or after the item
            # table (13C171: الاجمالي | 457.420 | ...). Their description is
            # purely a totals label, so they are page summaries, not items —
            # even when the row carries amounts.
            desc_label = (item["description"] or "").strip().lower()
            if desc_label in _TOTALS_LABELS:
                continue
            numeric = (
                _has_digit(item["barcode"])
                or _has_digit(item["item_code"])
                or _has_digit(
                    item["case_quantity"]
                    + item["piece_quantity"]
                    + item["price"]
                    + item["total_amount"]
                )
            )
            if not numeric:
                continue
            # Footer rows inside the item table ("amount in words", discount
            # percentages, "المجموع" grand totals) describe the page, not an
            # item: no barcode, no code-like item code and no non-zero
            # quantity. A code-like item code is judged by its longest digit
            # run — "0.000%" and Arabic percentage labels are not codes.
            # Price/total are deliberately not identity: the words rows
            # carry the page grand total.
            if item["description"] and not (
                _has_digit(item["barcode"])
                or (
                    _has_digit(item["item_code"])
                    and not ARABIC_RE.search(item["item_code"])
                    and _max_digit_run(item["item_code"]) >= 4
                )
                or _nonzero_amount(item["case_quantity"])
                or _nonzero_amount(item["piece_quantity"])
            ):
                continue
            if not (
                item["case_quantity"].strip()
                or item["piece_quantity"].strip()
                or item["price"].strip()
                or item["total_amount"].strip()
            ):
                # Nothing usable survived in this row (Seddiq page 2: the
                # OCR lost the quantity/price/total cells outright). Surface
                # it instead of shipping a silently empty CSV row.
                unrecoverable.setdefault(page_number, []).append(
                    item["item_code"] or (item["description"] or "")[:24]
                )
            items_by_page.setdefault(page_number, []).append((item, serial))

    # Line numbers are assigned over kept rows only, so dropped junk rows
    # (page headers, notes) do not shift the numbering.
    items: list[dict[str, str]] = []
    for page_number, page_items in items_by_page.items():
        line_no = 0
        for item, serial in page_items:
            if serial.isdigit() and len(serial) <= 4:
                item["line"] = serial
            else:
                line_no += 1
                item["line"] = str(line_no)
            items.append(item)

    # Rows that survived the item filters but carry no quantity, price or
    # total (Seddiq page 2: the OCR lost the row's numeric cells outright).
    # Emitted after the row pass because the tracking dict is filled there.
    for page_number in sorted(unrecoverable, key=_page_sort_key):
        codes = ", ".join(unrecoverable[page_number][:5])
        warning = (
            f"page {page_number}: item data missing from the OCR output - "
            f"no quantity, price or total survived for row(s) {codes}"
        )
        logger.warning(warning)
        if warnings is not None:
            warnings.append(warning)

    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=ITEM_COLUMNS, extrasaction="ignore")
    writer.writeheader()
    writer.writerows(items)
    return buffer.getvalue()


def transcription_to_csv(
    transcription: Transcription, warnings: list[str] | None = None
) -> str:
    """Fixed-schema line-items CSV, interpreted under the customer's layout.

    The customer is read from the document annotation (the store issuing
    the PO, from its letterhead); its `customer_column_map.csv` profile
    — if one matches — reinterprets the column labels for the whole
    conversion.
    """
    annotation = transcription.annotation
    customer = getattr(annotation, "customer_name", "") or ""
    tokens = activate(customer)
    try:
        return _build_items_csv(transcription, warnings)
    finally:
        deactivate(tokens)


def _page_sort_key(page: str):
    try:
        return (0, int(page))
    except ValueError:
        return (1, page)


def csv_base_name(transcription: Transcription) -> str:
    """File name for CSV exports: the customer-provided order number when available."""
    order_number = (transcription.annotation.order_number if transcription.annotation else "").strip()
    base = order_number or transcription.file_name.rsplit(".", 1)[0]
    return re.sub(r"[^A-Za-z0-9_-]+", "_", base).strip("_") or "transcription"


def transcription_to_header_csv(transcription: Transcription) -> str:
    """Fixed-schema header CSV: a single row of order-level fields."""
    annotation = transcription.annotation
    translations = (transcription.translations or {}).get("fields", {})

    def field(name: str) -> str:
        value = getattr(annotation, name, "") if annotation else ""
        translated = translations.get(f"annotation.{name}")
        if isinstance(translated, str) and translated.strip():
            return translated.strip()
        return (value or "").strip()

    # The user keys mappings.csv on the customer name as they know it -
    # often the Arabic spelling printed on the PO. The translation pass
    # rewrites the annotation into English, so try the raw extracted name
    # first and the translated spelling only as a fallback.
    raw_customer = (getattr(annotation, "customer_name", "") or "").strip() if annotation else ""
    raw_branch = (getattr(annotation, "branch", "") or "").strip() if annotation else ""
    customer_code, branch_code = lookup_customer(raw_customer, raw_branch)
    translated_customer = field("customer_name")
    if not customer_code and translated_customer and translated_customer != raw_customer:
        customer_code, branch_code = lookup_customer(
            translated_customer, field("branch")
        )

    row = {
        "internal_customer_code": customer_code,
        "branch_code": branch_code,
        "order_number": field("order_number"),
        "order_date": field("order_date"),
        "delivery_date": field("delivery_date"),
        "discount_free_of_cost_instructions": field("discount_free_instructions"),
    }

    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=HEADER_COLUMNS)
    writer.writeheader()
    writer.writerow(row)
    return buffer.getvalue()


# ---------------------------------------------------------------------------
# Cross-page column-order canonicalization
# ---------------------------------------------------------------------------

# A table is treated as the item table when its (mapped) header contains at
# least this many of these signature column names.
ITEM_SIGNATURE_COLUMNS = {"barcode", "item_code", "description", "serial_no"}


def _table_blocks(lines: list[str]) -> list[tuple[int, int]]:
    """Contiguous markdown-table line ranges (inclusive start/end indices)."""
    blocks: list[tuple[int, int]] = []
    start: int | None = None
    for i, line in enumerate(lines):
        if TABLE_LINE_RE.match(line):
            if start is None:
                start = i
        elif start is not None:
            blocks.append((start, i - 1))
            start = None
    if start is not None:
        blocks.append((start, len(lines) - 1))
    return blocks


def _parse_table_block(block_lines: list[str]) -> list[tuple[list[list[str]], list[list[str]]]] | None:
    """Parse raw markdown table lines into (header_rows, body_rows) tables.

    A contiguous block can hold several adjacent tables (e.g. an order-info
    table directly followed by the item table, with no blank line between,
    or an item table whose header row has no separator line under it).
    Each separator row starts a new table; a text row immediately followed by
    a data row also starts a new table.

    A block whose lines before the first separator are data rows (or which
    starts with the separator outright) is a continuation of a table that
    started on an earlier page: the OCR repeats the carried-over rows with
    no header. Such tables are returned with an empty header_rows list so
    callers can reuse the header of the table they continue.
    """
    def parse_line(line: str) -> list[str]:
        stripped = line.strip().removeprefix("|").removesuffix("|")
        return [cell.strip() for cell in stripped.split("|")]

    def is_text_line(line: str) -> bool:
        cells = parse_line(line)
        return any(cells) and not re.search(r"\d", line)

    def _looks_like_data_row(line: str) -> bool:
        """Mostly numeric cells -> a data row, not a (possibly garbled)
        header label row. Headers can pick up stray digits from OCR noise
        (e.g. "Purchse Tota1"), so a bare digit search is not enough."""
        cells = [cell.strip() for cell in parse_line(line)]
        non_empty = [cell for cell in cells if cell]
        # Label/value info tables (e.g. | التاريخ | 25032026 |) are two-cell
        # rows with one numeric cell; real item rows are wide.
        if len(non_empty) < 3:
            return False
        numeric = sum(
            1 for cell in non_empty if re.fullmatch(r"[-+]?[\d.,]+%?", cell)
        )
        return numeric * 2 >= len(non_empty)

    sep_indexes = [
        i for i, line in enumerate(block_lines) if SEPARATOR_RE.match(line)
    ]
    if not sep_indexes:
        return None

    pre_lines = block_lines[: sep_indexes[0]]
    continuation = all(_looks_like_data_row(line) for line in pre_lines if line.strip())
    if continuation:
        header_rows: list[list[str]] = []
    else:
        header_rows = [parse_line(line) for line in pre_lines]
        pre_lines = []

    tables: list[tuple[list[list[str]], list[list[str]]]] = []
    for n, sep_idx in enumerate(sep_indexes):
        seg_end = sep_indexes[n + 1] if n + 1 < len(sep_indexes) else len(block_lines)
        segment = block_lines[sep_idx + 1 : seg_end]
        if n == 0 and pre_lines:
            segment = pre_lines + segment

        # Digit-free, non-empty lines just before the next separator belong to
        # the next table (adjacent tables share no blank line).
        next_header_rows: list[list[str]] = []
        if n + 1 < len(sep_indexes):
            take = 0
            for line in reversed(segment):
                if not is_text_line(line):
                    break
                take += 1
            if take:
                next_header_rows = [
                    parse_line(line) for line in segment[len(segment) - take :]
                ]
                segment = segment[: len(segment) - take]

        # Sub-header row rendered directly after the separator (e.g. كرتون/حبة
        # under a spanning main heading): merge it into the current header.
        if len(segment) >= 2 and len(header_rows) == 1 and is_text_line(segment[0]):
            first = parse_line(segment[0])
            # A row whose every non-empty cell is a single character is an
            # OCR-mangled sub-header (e.g. كرتون/حبة reduced to ك/ح):
            # drop it instead of merging, so the main headers carry over.
            is_single_char_noise = all(len(cell) <= 1 for cell in first if cell)
            if not is_single_char_noise:
                header_rows.append(first)
            segment = segment[1:]

        # A text row immediately followed by a data row starts a new adjacent
        # table: some layouts render the item table's header without a
        # separator row, directly after the previous table's body.
        body: list[list[str]] = []
        i = 0
        while i < len(segment):
            if (
                is_text_line(segment[i])
                and i + 1 < len(segment)
                and re.search(r"\d", segment[i + 1])
            ):
                # Only tables with a real header start here (the text-row
                # rule); a headerless fragment at this point is a mid-block
                # split (e.g. a totals row after an empty row), not a page
                # continuation, so drop it as before.
                if header_rows and body:
                    tables.append((header_rows, body))
                header_rows = [parse_line(segment[i])]
                body = []
                i += 1
                continue
            body.append(parse_line(segment[i]))
            i += 1
        if body:
            tables.append((header_rows, body))
        header_rows = next_header_rows
    return tables or None


def canonicalize_table_columns(pages: list[dict]) -> None:
    """Reorder every page's item-table columns to match the first item table.

    Mistral OCR emits Arabic tables right-to-left on some pages and mirrored
    (left-to-right) on others, so identical tables get different header orders.
    Reordering the columns by their (mapped) names keeps the transcription and
    every downstream CSV consistent across pages. Operates in place on page
    dicts with a "markdown" key.
    """
    parsed = []  # (page, start, end, header_rows, body_rows, names)
    for page in pages:
        lines = page["markdown"].splitlines()
        for start, end in _table_blocks(lines):
            parsed_tables = _parse_table_block(lines[start : end + 1])
            if not parsed_tables:
                continue
            for header_rows, body_rows in parsed_tables:
                if not header_rows:
                    continue  # continuation table: no header to canonicalize
                column_count = max(len(row) for row in header_rows)
                names = _combine_header_rows(header_rows, column_count)
                parsed.append((page, start, end, header_rows, body_rows, names))

    canonical: list[str] | None = None
    for _, _, _, _, _, names in parsed:
        named = [n for n in names if not n.startswith("column_")]
        if len(names) >= 5 and len(ITEM_SIGNATURE_COLUMNS & set(named)) >= 2:
            canonical = names
            break
    if canonical is None:
        return

    for page, start, end, header_rows, body_rows, names in parsed:
        if names == canonical:
            continue
        named = [n for n in names if not n.startswith("column_")]
        overlap = len(set(named) & set(canonical))
        if overlap < 2 or overlap * 2 < len(named):
            continue  # e.g. a footer totals table: different table entirely
        _reorder_table_block(page, start, end, header_rows, body_rows, names, canonical)


# Internal column names treated as quantities when grafting an image-pass
# read onto the PDF-pass table (see merge_missing_columns).
_QUANTITY_COLUMN_NAMES = {
    "quantity", "required_quantity",
    "quantity_pieces", "required_quantity_pieces", "pieces",
    "quantity_cartons", "required_quantity_cartons",
    "cartons", "cases", "cartons_count",
}
_PIECES_COLUMN_NAMES = {"quantity_pieces", "required_quantity_pieces", "pieces"}
_CARTON_COLUMN_NAMES = {
    "quantity_cartons", "required_quantity_cartons",
    "cartons", "cases", "cartons_count",
}
# Sell-side columns used to cross-validate which quantity a grafted column
# really holds: unit sell price and line sell total.
_SELL_PRICE_COLUMN_NAMES = {"selling_price", "base_selling_price", "price", "unit_price"}
# Pack-size columns: on the scanned co-op layouts the pack sits in the
# unit/limit column (e.g. الوحدة = 96 pieces per carton).
_PACK_COLUMN_NAMES = {"uom", "limit"}


def _table_row_keys(names: list[str], body_rows: list[list[str]]) -> list[tuple[str, str]]:
    """(barcode, item_code) digits-only identity per body row."""
    barcode_idx = next((i for i, n in enumerate(names) if n == "barcode"), None)
    code_idx = next((i for i, n in enumerate(names) if n == "item_code"), None)

    def digits(text: str) -> str:
        return re.sub(r"\D", "", text or "")

    keys: list[tuple[str, str]] = []
    for cells in body_rows:
        barcode = (
            digits(cells[barcode_idx])
            if barcode_idx is not None and barcode_idx < len(cells)
            else ""
        )
        code = (
            digits(cells[code_idx])
            if code_idx is not None and code_idx < len(cells)
            else ""
        )
        keys.append((barcode, code))
    return keys


def _rebuild_table_lines(
    header_rows: list[list[str]], body_rows: list[list[str]]
) -> list[str]:
    """Render parsed header/body rows back as markdown table lines."""

    def fmt(row: list[str]) -> str:
        return "| " + " | ".join(row) + " |"

    count = max(len(row) for row in list(header_rows) + list(body_rows))
    lines = [fmt(row) for row in header_rows]
    lines.append("| " + " | ".join(["---"] * count) + " |")
    lines.extend(fmt(row) for row in body_rows)
    return lines


def merge_missing_columns(original_markdown: str, image_markdown: str) -> str | None:
    """Graft quantity columns from an image-pass read onto the PDF-pass table.

    When the PDF pass reads a page's item table cleanly but loses a whole
    column group (scanned co-op orders drop الكميات المطلوبة), the image
    retry recovers the numbers but garbles the Arabic descriptions and
    shifts the trailing money columns, so replacing the page wholesale
    trades text quality for quantities. Instead, match the two tables row
    by row on barcode / item code and append only the quantity columns the
    original lacks, keeping the original's text, prices and totals.

    The image pass can also mislabel the quantity columns (sub-header row
    shifted, so piece values sit under a carton heading, or a bare generic
    quantity column). Grafted labels are therefore cross-checked with the
    row's own sell math: unit sell price × pieces = line sell total, and
    carton counts satisfy total = price × (pieces + cartons × pack), with
    the pack size read from the unit/limit column. When the evidence says a
    column holds pieces (or cartons) rather than what its label claims, the
    grafted heading is corrected before the merge.

    Returns the merged markdown, or None when no confident merge exists
    (the caller then falls back to whole-page replacement).
    """

    def collect(markdown: str):
        lines = markdown.splitlines()
        tables = []
        for start, end in _table_blocks(lines):
            parsed = []
            for header_rows, body_rows in (
                _parse_table_block(lines[start : end + 1]) or []
            ):
                if not header_rows or not body_rows:
                    continue
                column_count = max(len(row) for row in header_rows)
                names = _combine_header_rows(header_rows, column_count)
                parsed.append((header_rows, body_rows, names))
            if parsed:
                tables.append((start, end, parsed))
        return tables

    try:
        def qname(n: str) -> str:
            """Normalized quantity-column name (dedupe suffix stripped)."""
            return re.sub(r"_\d+$", "", n or "").strip().lower()

        orig_tables = collect(original_markdown)
        img_tables = collect(image_markdown)
        if not orig_tables or not img_tables:
            return None

        # Base table: the original table that identifies its rows by
        # barcode / item code, preferring the one with the most rows.
        base_entry = None
        base_table = None
        for entry in orig_tables:
            for table in entry[2]:
                if not any(n in ("barcode", "item_code") for n in table[2]):
                    continue
                if base_table is None or len(table[1]) > len(base_table[1]):
                    base_entry = entry
                    base_table = table
        if base_table is None or base_entry is None:
            return None
        base_header, base_body, base_names = base_table
        base_column_count = max(len(row) for row in base_header)
        base_keys = _table_row_keys(base_names, base_body)

        # Donor: the image-pass table matching the most base rows while
        # carrying quantity columns the base lacks.
        best = None
        for _, _, parsed in img_tables:
            for donor_header, donor_body, donor_names in parsed:
                if not any(qname(n) in _QUANTITY_COLUMN_NAMES for n in donor_names):
                    continue
                missing = [
                    i
                    for i, n in enumerate(donor_names)
                    if qname(n) in _QUANTITY_COLUMN_NAMES and n not in base_names
                ]
                if not missing:
                    continue
                donor_keys = _table_row_keys(donor_names, donor_body)
                index: dict[tuple[str, str], int] = {}
                for i, (b, c) in enumerate(donor_keys):
                    if b:
                        index.setdefault(("b", b), i)
                    if c:
                        index.setdefault(("c", c), i)
                match_of: list = []
                matches = 0
                for b, c in base_keys:
                    di = index.get(("b", b)) if b else None
                    if di is None and c:
                        di = index.get(("c", c))
                    match_of.append(di)
                    if di is not None:
                        matches += 1
                if best is None or matches > best[0]:
                    best = (matches, missing, donor_header, donor_body, donor_names, match_of)
        if best is None:
            return None
        matches, missing, donor_header, donor_body, donor_names, match_of = best
        if matches < 2 or matches < 0.5 * len(base_body):
            return None

        aligned = None
        if len(donor_header) >= 2:
            aligned = _align_sub_header(donor_header[0], donor_header[1])

        # Sell-math evidence per matched row: (grafted column values, implied
        # pieces = line sell total / unit sell price, pack size).
        price_idxs = [i for i, n in enumerate(base_names) if n in _SELL_PRICE_COLUMN_NAMES]
        sales_idx = next((i for i, n in enumerate(base_names) if n == "sales_total"), None)
        pack_idxs = [i for i, n in enumerate(base_names) if n in _PACK_COLUMN_NAMES]
        evidence: list[tuple[dict, float, float | None]] = []
        for bi, di in enumerate(match_of):
            if di is None or sales_idx is None:
                continue
            base_row = base_body[bi]
            if sales_idx >= len(base_row):
                continue
            total = _numeric_value(base_row[sales_idx])
            price = None
            for i in price_idxs:
                if i < len(base_row):
                    price = _numeric_value(base_row[i])
                    if price:
                        break
            if not price or total is None or total <= 0:
                continue
            implied = total / price
            if implied <= 0 or abs(implied - round(implied)) > 0.02:
                continue
            pack = None
            for i in pack_idxs:
                if i < len(base_row):
                    pack = _numeric_value(base_row[i])
                    if pack:
                        break
            donor_row = donor_body[di]
            row_values = {
                idx: (_numeric_value(donor_row[idx]) if idx < len(donor_row) else None)
                for idx in missing
            }
            evidence.append((row_values, round(implied), pack))

        # Graft specs: (donor column index, main header cell, sub header cell).
        graft_specs: list[list] = []
        for idx in missing:
            main_cell = donor_header[0][idx] if idx < len(donor_header[0]) else ""
            sub_cell = aligned[idx] if aligned and idx < len(aligned) else ""
            graft_specs.append([idx, main_cell, sub_cell])

        pieces_idx = next(
            (i for i in missing if qname(donor_names[i]) in _PIECES_COLUMN_NAMES),
            None,
        )
        cartons_idx = next(
            (i for i in missing if qname(donor_names[i]) in _CARTON_COLUMN_NAMES),
            None,
        )
        if pieces_idx is not None and cartons_idx is not None:
            # Both labelled columns present: check whether their labels are
            # exchanged (piece values under the carton heading and vice versa).
            confirmed = swapped = 0
            for row_values, implied, pack in evidence:
                v_p = row_values.get(pieces_idx) or 0.0
                v_c = row_values.get(cartons_idx) or 0.0
                if v_p <= 0 and v_c <= 0:
                    continue
                if pack:
                    if abs(implied - (v_p + v_c * pack)) <= 0.02 or (
                        v_c == 0 and abs(implied - v_p) <= 0.02
                    ):
                        confirmed += 1
                    if (v_p == 0 and abs(implied - v_c) <= 0.02) or (
                        v_c == 0 and abs(implied - v_p * pack) <= 0.02
                    ):
                        swapped += 1
                else:
                    if v_c == 0 and abs(implied - v_p) <= 0.02:
                        confirmed += 1
                    if v_p == 0 and abs(implied - v_c) <= 0.02:
                        swapped += 1
            if swapped >= 2 and swapped > confirmed:
                spec_p = next(s for s in graft_specs if s[0] == pieces_idx)
                spec_c = next(s for s in graft_specs if s[0] == cartons_idx)
                # Exchange only the sub-heading cells: the main group cell
                # (e.g. الكميات المطلوبة) stays anchored to its own column so
                # the carried-over heading keeps spanning the pair.
                spec_p[2], spec_c[2] = spec_c[2], spec_p[2]
        else:
            # Generic columns (sub-headings lost in the image pass), or a
            # single quantity column: use the sell math to decide whether
            # each column holds pieces or cartons.
            def _score(idx: int) -> int:
                """pieces evidence minus carton evidence for one column."""
                pieces_evidence = carton_evidence = 0
                for row_values, implied, pack in evidence:
                    v = row_values.get(idx) or 0.0
                    if v <= 0:
                        continue
                    if abs(implied - v) <= 0.02:
                        pieces_evidence += 1
                    if pack and abs(implied - v * pack) <= 0.02:
                        carton_evidence += 1
                return pieces_evidence - carton_evidence

            generic_idxs = [
                i
                for i in missing
                if qname(donor_names[i]) in ("required_quantity", "quantity")
            ]
            if len(generic_idxs) == 2:
                # The document's quantity group spans two sub-columns whose
                # sub-headings (حبة | كرتون) were lost. Relabel the pair in
                # layout order, oriented by the sell-math evidence.
                first, second = sorted(generic_idxs)
                if _score(first) >= _score(second):
                    subs = ("حبة", "كرتون")
                else:
                    subs = ("كرتون", "حبة")
                for idx, sub in zip((first, second), subs):
                    spec = next(s for s in graft_specs if s[0] == idx)
                    spec[2] = sub
            for spec in graft_specs:
                idx = spec[0]
                if idx in generic_idxs:
                    continue
                if qname(donor_names[idx]) not in _QUANTITY_COLUMN_NAMES:
                    continue
                pieces_evidence = carton_evidence = 0
                for row_values, implied, pack in evidence:
                    v = row_values.get(idx) or 0.0
                    if v <= 0:
                        continue
                    if abs(implied - v) <= 0.02:
                        pieces_evidence += 1
                    if pack and abs(implied - v * pack) <= 0.02:
                        carton_evidence += 1
                if pieces_evidence >= 2 and pieces_evidence > carton_evidence:
                    spec[2] = "حبة"
                elif carton_evidence >= 2 and carton_evidence > pieces_evidence:
                    spec[2] = "كرتون"

        new_header: list[list[str]] = []
        for row in base_header:
            new_header.append(list(row) + [""] * (base_column_count - len(row)))
        grafted: list[int] = []
        for spec in graft_specs:
            idx = spec[0]
            values = [
                donor_body[di][idx] if idx < len(donor_body[di]) else ""
                for di in match_of
                if di is not None
            ]
            if not any((v or "").strip() for v in values):
                continue
            for r, row in enumerate(new_header):
                if aligned is not None and r < 2 and len(donor_header) >= 2:
                    cell = spec[1] if r == 0 else spec[2]
                else:
                    cell = spec[2] or spec[1]
                row.append(cell)
            grafted.append(idx)
        if not grafted:
            return None
        new_width = base_column_count + len(grafted)
        for row in new_header:
            row.extend([""] * (new_width - len(row)))

        new_body: list[list[str]] = []
        hits = 0
        for cells, di in zip(base_body, match_of):
            row = list(cells) + [""] * (base_column_count - len(cells))
            if di is None:
                row.extend([""] * len(grafted))
            else:
                donor_row = donor_body[di]
                values = [(donor_row[i] if i < len(donor_row) else "") for i in grafted]
                if any((v or "").strip() for v in values):
                    hits += 1
                row.extend(values)
            new_body.append(row)
        if not hits:
            return None

        # Splice the rebuilt block back into the page.
        start, end, block_tables = base_entry
        lines = original_markdown.splitlines()
        new_lines = list(lines[:start])
        for table in block_tables:
            if table is base_table:
                new_lines.extend(_rebuild_table_lines(new_header, new_body))
            else:
                new_lines.extend(_rebuild_table_lines(table[0], table[1]))
        new_lines.extend(lines[end + 1 :])
        merged = "\n".join(new_lines)

        before = _markdown_table_rows(original_markdown) or []
        after = _markdown_table_rows(merged) or []
        if len(after) < len(before):
            return None
        return merged
    except Exception:
        return None


def _reorder_table_block(

    page: dict,
    start: int,
    end: int,
    header_rows: list[list[str]],
    body_rows: list[list[str]],
    names: list[str],
    canonical: list[str],
) -> None:
    lines = page["markdown"].splitlines()

    # Map each canonical column to this table's column (first unused match,
    # so duplicated names line up in order).
    used: set[int] = set()
    mapping: list[int | None] = []
    for name in canonical:
        index = next(
            (i for i, n in enumerate(names) if n == name and i not in used),
            None,
        )
        mapping.append(index)
        if index is not None:
            used.add(index)
    # Columns of this table that have no canonical counterpart keep their
    # relative order after the canonical ones.
    order: list[int | None] = mapping + [i for i in range(len(names)) if i not in used]

    def cell(cells: list[str], i: int | None) -> str:
        return cells[i] if i is not None and i < len(cells) else ""

    # Sub-header row (last header row) and body rows simply follow the column
    # mapping, so every cell stays under its own heading.
    sub_row = header_rows[-1] if len(header_rows) >= 2 else None
    new_sub = [cell(sub_row, i) for i in order] if sub_row is not None else None

    # Rebuild the main header row: on mirrored pages the spanning heading text
    # sits at the far cell of its span, which breaks the carry heuristic. Put
    # each spanning text back on the FIRST column of its sub-header group.
    main_row = header_rows[0]
    new_main: list[str] = []
    j = 0
    while j < len(order):
        if new_sub is not None and new_sub[j]:
            group = j
            while group + 1 < len(new_sub) and new_sub[group + 1]:
                group += 1
            text = next(
                (cell(main_row, order[k]) for k in range(j, group + 1) if cell(main_row, order[k])),
                "",
            )
            new_main.append(text)
            for k in range(j + 1, group + 1):
                new_main.append("")
            j = group + 1
        else:
            new_main.append(cell(main_row, order[j]))
            j += 1

    new_header_rows = [new_main]
    if new_sub is not None:
        new_header_rows.append(new_sub)

    width = len(order)
    new_lines = ["| " + " | ".join(row) + " |" for row in new_header_rows]
    new_lines.append("| " + " | ".join(["---"] * width) + " |")
    new_lines.extend(
        "| " + " | ".join(cell(row, i) for i in order) + " |" for row in body_rows
    )
    lines[start : end + 1] = new_lines
    page["markdown"] = "\n".join(lines)
