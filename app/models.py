from pydantic import BaseModel, Field


class KeyInformation(BaseModel):
    field: str = Field(
        description=(
            "Canonical English column name in snake_case, e.g. 'customer_name', "
            "'order_number', 'order_date', 'quantity', 'total_amount', 'store'. "
            "Map the original field label (which may be in Arabic or any language) "
            "to the closest canonical English name."
        )
    )
    value: str = Field(description="Value of the extracted field as written in the document.")
    value_english: str = Field(
        description=(
            "English version of the value: translate or transliterate non-English "
            "values (e.g. Arabic names, addresses, item descriptions) into English. "
            "If the value is already in English, repeat it unchanged."
        )
    )
    unit: str = Field(
        description=(
            "Unit of measure of the value as stated or implied by the document context, "
            "e.g. pieces, cases, boxes, cartons, kg, litres. Use the most specific unit "
            "supported by the document; if a conversion is stated, include it, "
            "e.g. 'cases (12 pieces per case)'. Use 'unspecified' when the document "
            "gives no basis to determine the unit."
        )
    )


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
            "The customer / association / company the order is addressed to, "
            "exactly as written (e.g. 'جمعية مدينة سعد التعاونية'). "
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
    header_fields: list[KeyInformation] = Field(
        description=(
            "Fields found in the document header (the block at the top of the page, "
            "before the line-item table), such as customer name, addresses, store, "
            "order date, delivery date, order number."
        )
    )
    footer_fields: list[KeyInformation] = Field(
        description=(
            "Fields found in the document footer (everything after the line-item "
            "table), such as totals, taxes, payment terms, signatures, notes."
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


ALLOWED_SUFFIXES = {".pdf", ".png", ".jpg", ".jpeg", ".webp", ".gif"}


def is_supported_file(filename: str) -> bool:
    suffix = "." + filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    return suffix in ALLOWED_SUFFIXES
