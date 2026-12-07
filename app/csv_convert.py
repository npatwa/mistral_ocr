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
    "م": "serial_no",
    "اجمالي الشراء": "purchase_total",
    "اجمالي بيع": "sales_total",
    "اجمالي تكلفة": "total_cost",
    "فروق الأسعار": "price_differences",
    "اجمالي المجاني": "total_free",
    "الصافي": "net_total",
}


def _map_column_name(name: str) -> str:
    normalized = unicodedata.normalize("NFKC", name).strip()
    mapped = ARABIC_COLUMN_MAP.get(normalized)
    if mapped:
        return mapped
    # Try without a parenthetical qualifier, e.g. "مجني (ملي/سنه)" -> "مجني"
    base = normalized.split("(", 1)[0].strip()
    if base and base != normalized:
        mapped = ARABIC_COLUMN_MAP.get(base)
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
        if not has_digits and has_text:
            header_rows.append(first)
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
            # tables and section headers that have none of these.
            if not (item["barcode"] or item["item_code"] or item["description"]):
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
