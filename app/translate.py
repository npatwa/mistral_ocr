import json
import re

from mistralai import Mistral, UserMessage

from .csv_convert import contains_arabic
from .models import Transcription

TRANSLATE_PROMPT = (
    "You are given JSON extracted from a business document. Some values may be in "
    "Arabic. Translate every Arabic value into natural English: names, addresses, "
    "item descriptions, notes. Keep numbers (including Arabic-Indic numerals - "
    "convert them to Western digits), product codes, order numbers, dates and "
    "currency codes unchanged. Do not translate keys, only values.\n"
    "Respond with ONLY a JSON object, no markdown, of this exact shape:\n"
    '{"fields": {"header_fields.0": "English value", ...}, '
    '"rows": [{"row": 0, "values": {"<column name>": "English cell", ...}}, ...]}\n'
    "The fields keys and the row column names must be copied exactly from the "
    "input. Every input field and every table row must appear in the output.\n\n"
    "Input:\n"
)


def _collect_table_rows(transcription: Transcription) -> list[dict[str, str]]:
    from .csv_convert import _markdown_table_rows

    rows: list[dict[str, str]] = []
    # Mirror transcription_to_csv's header carry so continuation pages produce
    # the same rows in the same order (translation indices must stay aligned).
    header_carry: dict = {}
    for page in transcription.pages:
        table_rows = _markdown_table_rows(page.markdown, header_carry)
        if table_rows:
            rows.extend(table_rows)
    return rows


def _parse_json_response(text: str) -> dict:
    text = text.strip()
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text, flags=re.MULTILINE)
    start = text.find("{")
    end = text.rfind("}")
    if start == -1 or end == -1:
        raise ValueError("Model response contains no JSON object")
    return json.loads(text[start : end + 1])


def translate_transcription(
    client: Mistral, transcription: Transcription
) -> dict | None:
    """Translate Arabic field values and table cells to English via mistral-small-latest.

    Returns {"fields": {key: english}, "rows": [{row, values: {column: english}}]}
    or None if there is nothing to translate.
    """
    annotation = transcription.annotation
    fields: dict[str, str] = {}
    if annotation:
        for i, item in enumerate(annotation.header_fields):
            if contains_arabic(item.value):
                fields[f"header_fields.{i}"] = item.value
        for i, item in enumerate(annotation.footer_fields):
            if contains_arabic(item.value):
                fields[f"footer_fields.{i}"] = item.value
        for key in (
            "customer_name",
            "branch",
            "order_date",
            "delivery_date",
            "discount_free_instructions",
        ):
            value = getattr(annotation, key, "")
            if contains_arabic(value):
                fields[f"annotation.{key}"] = value

    rows = _collect_table_rows(transcription)
    table_input = [
        {"row": index, "values": row}
        for index, row in enumerate(rows)
        if any(contains_arabic(cell) for cell in row.values())
    ]

    if not fields and not table_input:
        return None

    payload = {"fields": fields, "rows": table_input}
    response = client.chat.complete(
        model="mistral-small-latest",
        messages=[
            UserMessage(
                content=TRANSLATE_PROMPT + json.dumps(payload, ensure_ascii=False)
            )
        ],
    )
    content = response.choices[0].message.content if response.choices else ""
    if not isinstance(content, str):
        content = "".join(
            part.text for part in (content or []) if hasattr(part, "text")
        )
    parsed = _parse_json_response(content)

    return {
        "fields": parsed.get("fields", {}) if isinstance(parsed.get("fields"), dict) else {},
        "rows": parsed.get("rows", []) if isinstance(parsed.get("rows"), list) else [],
    }
