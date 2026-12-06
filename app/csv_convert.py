import csv
import io
import re
import unicodedata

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
}


def _map_column_name(name: str) -> str:
    normalized = unicodedata.normalize("NFKC", name).strip()
    return ARABIC_COLUMN_MAP.get(normalized, normalized)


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


def _markdown_table_rows(markdown: str) -> list[dict[str, str]] | None:
    table_lines = [
        line for line in markdown.splitlines() if re.match(r"^\s*\|.*\|\s*$", line)
    ]
    if len(table_lines) < 2:
        return None

    def parse_line(line: str) -> list[str]:
        stripped = line.strip().removeprefix("|").removesuffix("|")
        return [cell.strip() for cell in stripped.split("|")]

    header = [_map_column_name(name) for name in parse_line(table_lines[0])]
    body_lines = [
        line for line in table_lines[1:] if not re.match(r"^\s*\|[\s:|-]+\|\s*$", line)
    ]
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


def transcription_to_csv(transcription: Transcription) -> str:
    rows: list[dict[str, str]] = []
    for page in transcription.pages:
        table_rows = _markdown_table_rows(page.markdown)
        if table_rows:
            for row in table_rows:
                row["page"] = str(page.index + 1)
            rows.extend(table_rows)

    if not rows:
        rows = [
            {"page": str(page.index + 1), "content": page.markdown}
            for page in transcription.pages
        ]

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

    if rows:
        _apply_store_uom_rule(rows, _matching_uom(transcription))
    else:
        annotation = transcription.annotation
        rows = [
            {"field": "document_type", "value": annotation.document_type if annotation else "", "unit": ""},
            {"field": "language", "value": annotation.language if annotation else "", "unit": ""},
            {"field": "title", "value": annotation.title if annotation else "", "unit": ""},
            {"field": "summary", "value": annotation.summary if annotation else "", "unit": ""},
            *[
                {
                    "field": item.field,
                    "value": item.value,
                    "value_english": item.value_english,
                    "unit": item.unit,
                }
                for section in ("header_fields", "footer_fields")
                for item in (getattr(annotation, section, []) if annotation else [])
            ],
        ]

    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=sorted({key for row in rows for key in row}))
    writer.writeheader()
    writer.writerows(rows)
    return buffer.getvalue()


def csv_base_name(transcription: Transcription) -> str:
    """File name for CSV exports: the customer-provided order number when available."""
    order_number = (transcription.annotation.order_number if transcription.annotation else "").strip()
    base = order_number or transcription.file_name.rsplit(".", 1)[0]
    return re.sub(r"[^A-Za-z0-9_-]+", "_", base).strip("_") or "transcription"


def transcription_to_summary_csv(transcription: Transcription) -> str:
    """CSV of the document header and footer fields."""
    rows: list[dict[str, str]] = []
    annotation = transcription.annotation
    translations = (transcription.translations or {}).get("fields", {})
    for section, model_section, fields in (
        ("header", "header_fields", annotation.header_fields if annotation else []),
        ("footer", "footer_fields", annotation.footer_fields if annotation else []),
    ):
        for index, item in enumerate(fields):
            english = item.value_english
            translated = translations.get(f"{model_section}.{index}")
            if translated and isinstance(translated, str) and translated.strip():
                english = translated
            rows.append(
                {
                    "section": section,
                    "field": item.field,
                    "value": item.value,
                    "value_english": english,
                    "unit": item.unit,
                }
            )

    buffer = io.StringIO()
    writer = csv.DictWriter(
        buffer, fieldnames=["section", "field", "value", "value_english", "unit"]
    )
    writer.writeheader()
    writer.writerows(rows)
    return buffer.getvalue()
