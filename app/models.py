from pydantic import BaseModel, Field


# The annotation schema is kept minimal on purpose: the model generates the
# annotation JSON token-by-token inside the same ocr.process call that
# transcribes the pages, so every extra field directly adds to ocr_seconds.
# Only the fields consumed by the header CSV (and CSV file naming) are
# extracted; nothing else is used downstream.
class DocumentAnnotation(BaseModel):
    document_type: str = Field(
        description="The type of the document, e.g. invoice, receipt, report, form."
    )
    language: str = Field(description="The language of the document.")
    title: str = Field(description="The title or main heading of the document.")
    summary: str = Field(description="A concise summary of the document content.")
    order_number: str = Field(
        description=(
            "The customer-provided order number (purchase order, sales order, "
            "order reference) exactly as written in the document. "
            "Empty string if the document contains none."
        )
    )
    customer_name: str = Field(
        description=(
            "The customer / company / association that issues this purchase "
            "order, as printed in the document header (letterhead) on the "
            "first page - the store or buyer, not the supplier the order is "
            "sent to. Exactly as written, in the document's own language: an "
            "Arabic PO gives the Arabic name (e.g. "
            "'جمعية أبو حليفة التعاونية'), an English PO the "
            "English name (e.g. 'City Hypermarket Commercial Co KSCC'). "
            "Empty string if none."
        )
    )
    branch: str = Field(
        description=(
            "The branch / delivery site / location line exactly as written "
            "(e.g. 'الي موقع 18 - فرع قطعة (9ج)'). Empty string if none."
        )
    )
    order_date: str = Field(
        description="The order date exactly as written in the document. Empty string if none."
    )
    delivery_date: str = Field(
        description=(
            "The delivery / supply date (e.g. 'رقم التزويد: 2026-11-12') "
            "exactly as written. Empty string if none."
        )
    )
    discount_free_instructions: str = Field(
        description=(
            "Any instructions about discounts or free-of-cost goods, verbatim, "
            "e.g. '5% خصم من الحساب + 8% مجاني جرد 2026 بشعار بعد التسليم'. "
            "Empty string if the document contains none."
        )
    )


class TranscriptionPage(BaseModel):
    index: int
    markdown: str


class Transcription(BaseModel):
    id: str
    file_name: str
    page_count: int
    pages: list[TranscriptionPage]
    annotation: DocumentAnnotation | None
    translations: dict | None = None
    created_at: str
    # Set when only a page range of the source PDF was transcribed
    # (1-based, inclusive). None when the whole document was processed.
    page_start: int | None = None
    page_end: int | None = None
    # Wall-clock durations (seconds) of the pipeline stages, measured per
    # transcription: "preprocess_seconds" (button press -> start of the
    # upload, incl. file read/page slicing), "upload_seconds" (files.upload
    # + get_signed_url round trips), "ocr_seconds" (main Mistral OCR API
    # transcription call), "retry_ocr_seconds" + "retry_pages" (image-retry
    # pass, when it ran) and "csv_seconds" (markdown/JSON -> CSV conversion).
    timings: dict[str, float] | None = None
    # Raw text-layer text per PDF page (same order as ``pages``), captured
    # at transcription time. Some scans carry a text layer whose barcode
    # digits survive even when the OCR pass drops them from the item-name
    # cell; the items-CSV conversion reads barcodes from here as a last
    # resort. None for non-PDF uploads.
    text_layer: list[str] | None = None
    # Warnings about pages whose parsed table layout deviated from the
    # document's majority layout (the OCR dropped or transposed cells) and
    # was re-aligned during CSV conversion; surfaced in the API response.
    layout_warnings: list[str] = []
    # True when the issuing customer is on the OCR-reliability watch list
    # (review_customers.csv): the OCR is known to mis-read this customer's
    # documents (split/shifted cells, dropped headers), so the output must
    # be reviewed by a human before it is trusted.
    needs_review: bool = False
    review_reason: str = ""
    # 1-based page numbers whose header contains طلب تزويد (supply request):
    # proforma orders, not purchase orders. These pages are excluded from
    # the generated CSVs and flagged in the UI; they remain in the raw
    # transcript so the flag can be verified against the source. Empty
    # when no page carries the marker.
    proforma_pages: list[int] = []
    # Aggregated OCR confidence (0..1) for the whole document, from the
    # OCR API's per-page confidence_scores (OCR 4.x models only). None
    # when confidence was unavailable - the UI hides the indicator rather
    # than guessing. Length-weighted page mean, floored by the weakest
    # page's score; see app/confidence.py.
    ocr_confidence: float | None = None
    # Per-page average confidence, aligned with ``pages`` by list position
    # (None entries where the API returned no score for that page).
    page_confidences: list[float | None] = []
    # Bucketed confidence level: "high", "medium", "low", or "" (no
    # confidence available). Computed server-side from env-tunable
    # thresholds so the UI, admin page and history all agree.
    confidence_level: str = ""


ALLOWED_SUFFIXES = {".pdf", ".png", ".jpg", ".jpeg", ".webp", ".gif"}


def is_supported_file(filename: str) -> bool:
    suffix = "." + filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    return suffix in ALLOWED_SUFFIXES
