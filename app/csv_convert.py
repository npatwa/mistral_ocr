import csv
import io
import re

from .models import Transcription


def _markdown_table_rows(markdown: str) -> list[dict[str, str]] | None:
    table_lines = [
        line for line in markdown.splitlines() if re.match(r"^\s*\|.*\|\s*$", line)
    ]
    if len(table_lines) < 2:
        return None

    def parse_line(line: str) -> list[str]:
        stripped = line.strip().removeprefix("|").removesuffix("|")
        return [cell.strip() for cell in stripped.split("|")]

    header = parse_line(table_lines[0])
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
    rows: list[dict[str, str]]
    for page in transcription.pages:
        table_rows = _markdown_table_rows(page.markdown)
        if table_rows:
            rows = table_rows
            break
    else:
        rows = [
            {"page": str(page.index + 1), "content": page.markdown}
            for page in transcription.pages
        ]

        if not rows:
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
                        "unit": item.unit,
                    }
                    for item in (annotation.key_information if annotation else [])
                ],
            ]

    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=sorted({key for row in rows for key in row}))
    writer.writeheader()
    writer.writerows(rows)
    return buffer.getvalue()
