"""Proforma-order page detection (طلب تزويد).

Some suppliers attach proforma pages to their purchase-order PDFs. A page
headed "طلب تزويد" (supply request) is a proforma order, not a purchase
order: its lines carry no real order quantities and must never reach the
items CSV. The rule: any page whose header region contains طلب تزويد is
excluded from the generated CSVs and flagged to the user; the page stays in
the raw transcript so the flag can be verified against the source.

Detection is deliberately conservative:
- only the header region (top lines) is checked, so a body reference like
  "against proforma request 123" never triggers the rule;
- both the OCR markdown and the PDF text layer are checked, because either
  alone can garble or drop the heading on poor scans;
- whitespace variants (multiple spaces, non-breaking spaces, line breaks
  between the two words) are normalized before matching.
"""

from __future__ import annotations

import logging
import re

logger = logging.getLogger("mistral-doc-app")

# The proforma marker: "طلب تزويد" (supply request). Matched against
# whitespace-normalized text.
PROFORMA_MARKER = "طلب تزويد"

# Normalized form of the marker: words joined by exactly one space.
_MARKER_RE = re.compile(r"طلب\s+تزويد")

# How many lines from the top of a page count as its "header". Purchase
# orders put the document title in the letterhead block above the tables;
# twelve lines comfortably covers it without reaching the item rows.
HEADER_LINES = 12


def _norm(text: str | None) -> str:
    """Collapse every whitespace variant to single spaces for matching."""
    if not text:
        return ""
    return re.sub(r"[\s\u00a0\u200f\u200e]+", " ", text)


def _header_region(text: str) -> str:
    """A page's header region, normalized.

    Everything before the first markdown table row counts as the header
    (the document title lives in the letterhead block above the tables),
    capped at HEADER_LINES lines; pages with no table fall back to the
    line cap. Stopping at the table guarantees a طلب تزويد mention inside
    the item table or order terms can never trigger the rule.
    """
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    header: list[str] = []
    for line in lines:
        if line.startswith("|"):
            break
        header.append(line)
    if not header:
        header = lines
    return _norm(" ".join(header[:HEADER_LINES]))


def is_proforma_page(markdown: str | None, text_layer_page: str | None = None) -> bool:
    """True when the page's header region contains طلب تزويد.

    Checks the OCR markdown first, then the PDF text layer (some scans
    keep the heading legible only in one of the two). A marker found in
    the page body alone never triggers the flag.
    """
    header = _header_region(markdown or "")
    if _MARKER_RE.search(header):
        return True
    if text_layer_page:
        return bool(_MARKER_RE.search(_header_region(text_layer_page)))
    return False


def find_proforma_pages(pages: list, text_layer: list[str] | None) -> list[int]:
    """1-based page numbers whose header contains طلب تزويد.

    ``pages`` are transcription pages (objects with ``index`` and
    ``markdown``); ``text_layer`` is the per-page PDF text layer aligned
    by index, or None for image uploads.
    """
    proforma: list[int] = []
    for page in pages:
        index = getattr(page, "index", None)
        if index is None and isinstance(page, dict):
            index = page.get("index")
        if index is None:
            continue
        layer_page = None
        if text_layer and 0 <= index < len(text_layer):
            layer_page = text_layer[index]
        markdown = getattr(page, "markdown", None)
        if markdown is None and isinstance(page, dict):
            markdown = page.get("markdown")
        if is_proforma_page(markdown, layer_page):
            proforma.append(index + 1)
    return proforma


def log_proforma_skip(file_name: str, proforma_pages: list[int]) -> None:
    """Server-side warning for skipped proforma pages."""
    if proforma_pages:
        logger.warning(
            "Proforma page(s) %s in %r are headed طلب تزويد (supply request) "
            "- excluded from the CSVs and flagged to the user",
            ", ".join(str(p) for p in proforma_pages),
            file_name,
        )
