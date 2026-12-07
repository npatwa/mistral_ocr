import csv
import io
import re
import unicodedata

from .mappings import lookup_customer
from .models import Transcription

STORE_UOM_RULES = {
    "kw_dc1_sanad": "pieces",
}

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
    "العدد": "quantity",
    "سعر الوحدة": "unit_price",
    "السعر": "price",
    "الاجمالي": "total",
    "الإجمالي": "total",
    "الاجمالى": "total",
    "المجموع": "total",
    "الوحدة": "uom",
    "وحدة القياس": "uom",
    "كود الصنف": "item_code",
    "رقم الصنف": "item_code",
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
    "قطع": "pieces",
    "حبة": "pieces",
    "كرتون": "cartons",
    "كراتين": "cartons",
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
    "اجمالي الشراء": "purchase_total",
    "اجمالي بيع": "sales_total",
    "اجمالي تكلفة": "total_cost",
    "فروق الأسعار": "price_differences",
    "اجمالي المجاني": "total_free",
    "الصافي": "net_total",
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


# Lookup table with normalized keys, built once at import time.
_NORMALIZED_COLUMN_MAP = {
    _normalize_arabic(name): mapped for name, mapped in ARABIC_COLUMN_MAP.items()
}


def _map_column_name(name: str) -> str:
    normalized = unicodedata.normalize("NFKC", name).strip()
    key = _normalize_arabic(normalized)
    mapped = _NORMALIZED_COLUMN_MAP.get(key)
    if mapped:
        return mapped
    # Try without a parenthetical qualifier, e.g. "مجني (ملي/سنه)" -> "مجني"
    base = key.split("(", 1)[0].strip()
    if base and base != key:
        mapped = _NORMALIZED_COLUMN_MAP.get(base)
        if mapped:
            return mapped
    return normalized


def _matching_uom(transcription: Transcription) -> str | None:
    text = "\n".join(page.markdown for page in transcription.pages).lower()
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


def _combine_header_rows(header_rows: list[list[str]], column_count: int) -> list[str]:
    """Combine one or more header rows into single column names.

    Supports multi-level headings: a main heading that spans several sub-columns
    is carried across the empty cells to its right in the top row, then joined
    with the sub-heading, e.g. الكمية over قطع/كراتين becomes
    quantity_pieces / quantity_cartons.
    """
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


def _markdown_table_rows(markdown: str) -> list[dict[str, str]] | None:
    table_lines = [
        line for line in markdown.splitlines() if TABLE_LINE_RE.match(line)
    ]
    if len(table_lines) < 2:
        return None

    def parse_line(line: str) -> list[str]:
        stripped = line.strip().removeprefix("|").removesuffix("|")
        return [cell.strip() for cell in stripped.split("|")]

    separator_index = next(
        (i for i, line in enumerate(table_lines) if SEPARATOR_RE.match(line)),
        None,
    )
    if separator_index is None or separator_index == 0:
        return None

    header_rows = [parse_line(line) for line in table_lines[:separator_index]]

    body_lines = [
        line for line in table_lines[separator_index + 1 :] if not SEPARATOR_RE.match(line)
    ]

    # Mistral OCR often renders the sub-header row (e.g. حبة/كرتون under a
    # spanning main heading) as the first row AFTER the separator. Detect it:
    # a row with no digits at all but at least one non-empty cell, followed by
    # rows that do contain data.
    if len(body_lines) >= 2 and len(header_rows) == 1:
        first = parse_line(body_lines[0])
        has_digits = re.search(r"\d", body_lines[0])
        has_text = any(cell for cell in first)
        # A row whose every non-empty cell is a single character is an
        # OCR-mangled sub-header (e.g. كرتون/حبة reduced to ك/ح):
        # drop it instead of merging, so the main headers carry over cleanly.
        is_single_char_noise = has_text and all(
            len(cell) <= 1 for cell in first if cell
        )
        if not has_digits and has_text and not is_single_char_noise:
            header_rows.append(first)
        if not has_digits and has_text:
            body_lines = body_lines[1:]

    column_count = max(len(row) for row in header_rows)
    header = _combine_header_rows(header_rows, column_count)
    rows = []
    for line in body_lines:
        cells = parse_line(line)
        rows.append(
            {
                (header[i] if i < len(header) and header[i] else f"column_{i + 1}"): (
                    cells[i] if i < len(cells) else ""
                )
                for i in range(max(len(header), len(cells)))
            }
        )
    return rows or None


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
ITEM_COLUMN_SOURCES = {
    "barcode": ["barcode"],
    "item_code": ["item_code"],
    "description": ["description", "item", "items"],
    "case_quantity": [
        "required_quantity_cartons",
        "quantity_cartons",
        "cartons",
        "cases",
        "cartons_count",
    ],
    "piece_quantity": [
        "required_quantity_pieces",
        "quantity_pieces",
        "pieces",
    ],
    "price": ["selling_price", "unit_price", "base_selling_price", "price"],
    "total_amount": ["purchase_total", "total_amount", "total", "sales_total"],
}


def _has_digit(text: str) -> bool:
    return any(ch.isdigit() for ch in text)


def _pick(row: dict[str, str], names: list[str]) -> str:
    """First non-empty value in row among the candidate column names."""
    lowered = {key.lower(): (value or "").strip() for key, value in row.items()}
    for name in names:
        value = lowered.get(name, "")
        if value:
            return value
    return ""


def transcription_to_csv(transcription: Transcription) -> str:
    """Fixed-schema line-items CSV: one row per ordered item across all pages."""
    rows: list[dict[str, str]] = []
    for page in transcription.pages:
        table_rows = _markdown_table_rows(page.markdown)
        if table_rows:
            for row in table_rows:
                row["page"] = str(page.index + 1)
            rows.extend(table_rows)

    translations = transcription.translations or {}
    row_translations = translations.get("rows", [])
    if row_translations:
        by_index = {
            entry.get("row"): entry.get("values", {})
            for entry in row_translations
            if isinstance(entry, dict)
        }
        for index, row in enumerate(rows):
            for column, english in by_index.get(index, {}).items():
                if column in row and isinstance(english, str) and english.strip():
                    row[column] = english

    uom_rule = _matching_uom(transcription)
    items: list[dict[str, str]] = []
    for page_number in sorted({row.get("page", "") for row in rows}, key=_page_sort_key):
        line_no = 0
        for row in rows:
            if row.get("page", "") != page_number:
                continue
            item = {column: "" for column in ITEM_COLUMNS}
            item["page"] = page_number
            for column, sources in ITEM_COLUMN_SOURCES.items():
                item[column] = _pick(row, sources)

            # A bare quantity column with no case/piece split: the store UOM
            # rule decides whether it counts as pieces or cases.
            if not item["case_quantity"] and not item["piece_quantity"]:
                generic = _pick(row, ["required_quantity", "quantity"])
                if generic:
                    if uom_rule == "pieces":
                        item["piece_quantity"] = generic
                    else:
                        item["case_quantity"] = generic

            serial = _pick(row, ["serial_no", "sr", "sr_no", "line"])
            if serial.isdigit():
                line = serial
            else:
                line_no += 1
                line = str(line_no)

            # Keep only real item rows: drop footer totals tables, notes
            # tables and section headers. Those junk rows never carry a
            # description or a barcode. A real item row must additionally
            # have a numeric barcode/item code or numeric quantity/price
            # data (documents without barcodes still pass).
            if not (item["description"] or item["barcode"]):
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
            item["line"] = line
            items.append(item)

    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=ITEM_COLUMNS, extrasaction="ignore")
    writer.writeheader()
    writer.writerows(items)
    return buffer.getvalue()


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

    customer_code, branch_code = lookup_customer(
        field("customer_name"), field("branch")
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


def _parse_table_block(block_lines: list[str]):
    """Parse raw markdown table lines into (header_rows, body_rows) cells."""
    def parse_line(line: str) -> list[str]:
        stripped = line.strip().removeprefix("|").removesuffix("|")
        return [cell.strip() for cell in stripped.split("|")]

    separator_index = next(
        (i for i, line in enumerate(block_lines) if SEPARATOR_RE.match(line)),
        None,
    )
    if separator_index is None or separator_index == 0:
        return None

    header_rows = [parse_line(line) for line in block_lines[:separator_index]]
    body_lines = [
        line
        for line in block_lines[separator_index + 1 :]
        if not SEPARATOR_RE.match(line)
    ]
    # Sub-header row rendered after the separator (see _markdown_table_rows).
    if len(body_lines) >= 2 and len(header_rows) == 1:
        first = parse_line(body_lines[0])
        has_digits = re.search(r"\d", body_lines[0])
        has_text = any(first)
        is_single_char_noise = has_text and all(
            len(cell) <= 1 for cell in first if cell
        )
        if not has_digits and has_text:
            if not is_single_char_noise:
                header_rows.append(first)
            body_lines = body_lines[1:]
    return header_rows, [parse_line(line) for line in body_lines]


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
            cells = _parse_table_block(lines[start : end + 1])
            if not cells:
                continue
            header_rows, body_rows = cells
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
