import json
import logging
import re

from mistralai.client import Mistral
from mistralai.client.errors.sdkerror import SDKError
from mistralai.client.models.usermessage import UserMessage

from .csv_convert import contains_arabic
from .models import Transcription

logger = logging.getLogger(__name__)

# Rows per translation call. A large multi-order document (e.g. a 21-page
# co-op PDF with 247 Arabic rows) overflows the model's output window in a
# single call: the JSON response truncates after the first ~60 rows and the
# remaining pages keep their raw, untranslated OCR text.
TRANSLATE_ROW_CHUNK = 40

TRANSLATE_PROMPT = (
    "You are given JSON extracted from a business document. Some values may be in "
    "Arabic. Translate every Arabic value into natural English: names, addresses, "
    "item descriptions, notes. Keep numbers (including Arabic-Indic numerals - "
    "convert them to Western digits), product codes, order numbers, dates and "
    "currency codes unchanged. Do not translate keys, only values.\n"
    "Respond with ONLY a JSON object, no markdown, of this exact shape:\n"
    '{"fields": {"annotation.customer_name": "English value", ...}, '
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


def _translate_request(client: Mistral, payload: dict) -> dict:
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
    return _parse_json_response(content)


def _translate_rows_chunk(client: Mistral, chunk: list) -> list:
    """Translate one chunk of rows, halving it on failure.

    A chunk can still overflow the model's output window when its rows
    carry long descriptions (one 40-row chunk of a 21-page co-op PDF
    failed while the other six succeeded). Retrying each half keeps
    making progress down to single rows instead of losing 40
    translations at once.
    """
    try:
        parsed = _translate_request(client, {"fields": {}, "rows": chunk})
    except (SDKError, ValueError) as error:
        if len(chunk) <= 1:
            logger.warning(
                "Translation of row %s skipped: %s",
                chunk[0].get("row") if chunk else "?",
                error,
            )
            return []
        logger.info(
            "Translation chunk of %d rows failed (%s); retrying as halves",
            len(chunk),
            error,
        )
        mid = len(chunk) // 2
        return _translate_rows_chunk(client, chunk[:mid]) + _translate_rows_chunk(
            client, chunk[mid:]
        )
    return parsed.get("rows", []) if isinstance(parsed.get("rows"), list) else []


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

    # Translate in bounded chunks so the model's response always fits its
    # output window. Row indices are global, so the merged result stays
    # aligned with transcription_to_csv's row order. A chunk whose response
    # cannot be parsed is skipped (logged) instead of losing every
    # translation on the document.
    chunks = [
        table_input[start : start + TRANSLATE_ROW_CHUNK]
        for start in range(0, len(table_input), TRANSLATE_ROW_CHUNK)
    ] or [[]]  # fields-only documents still get their one call
    translated_fields: dict[str, str] = {}
    translated_rows: list = []
    for chunk_index, chunk in enumerate(chunks):
        payload = {
            "fields": fields if chunk_index == 0 else {},
            "rows": chunk,
        }
        try:
            parsed = _translate_request(client, payload)
        except (SDKError, ValueError) as error:
            if chunk_index == 0:
                logger.warning(
                    "Translation of annotation fields skipped: %s", error
                )
            if chunk:
                # The annotation fields are dropped on retry; the rows are
                # recovered by halving the chunk.
                translated_rows.extend(_translate_rows_chunk(client, chunk))
            continue
        if chunk_index == 0 and isinstance(parsed.get("fields"), dict):
            translated_fields.update(parsed["fields"])
        if isinstance(parsed.get("rows"), list):
            translated_rows.extend(parsed["rows"])

    if not translated_fields and not translated_rows:
        return None

    return {
        "fields": translated_fields,
        "rows": translated_rows,
    }
