import json
from datetime import datetime, timezone

from mistralai import DocumentURLChunk, Mistral
from mistralai.extra import response_format_from_pydantic_model

from .csv_convert import canonicalize_table_columns
from .models import DocumentAnnotation, Transcription

DOCUMENT_ANNOTATION_PROMPT = (
    "The document may be in Arabic or any language. Extract each key field with "
    "its exact value and its unit of measure."
    "\nField names: always use canonical English snake_case column names, mapping "
    "from the original label. Common mappings include:\n"
    "- 'اسم العميل' / 'العميل' -> customer_name\n"
    "- 'رقم الطلب' / 'رقم امر الشراء' / 'رقم الاذن' -> order_number\n"
    "- 'التاريخ' / 'تاريخ الطلب' -> order_date\n"
    "- 'تاريخ التسليم' -> delivery_date\n"
    "- 'الكمية' / 'العدد' -> quantity\n"
    "- 'سعر الوحدة' -> unit_price\n"
    "- 'الاجمالي' / 'المجموع' / 'الإجمالي' -> total_amount\n"
    "- 'المتجر' / 'المستودع' / 'المخزن' -> store\n"
    "- 'العنوان' -> address\n"
    "- 'الهاتف' / 'الجوال' -> phone\n"
    "- 'خصم' -> discount, 'مجاني' / 'مجني' -> free_of_cost\n"
    "For labels not in this list, choose the closest sensible English snake_case name."
    "\nValues: keep 'value' exactly as written in the document; in 'value_english' "
    "provide the English translation or transliteration of non-English values "
    "(names, addresses, item descriptions), or repeat the value if already English."
    "\nQuantities may be expressed in different units in different documents, "
    "for example pieces, cases, boxes or cartons. Use the document's own labels, "
    "column headers (e.g. 'Qty', 'UOM', 'Units', 'No. of Cases', 'الكمية', 'الوحدة') "
    "and packaging or packing-list notes to decide whether a quantity is in pieces, "
    "cases or another unit. If the quantity is in cases and the number of pieces "
    "per case is stated, record the unit as e.g. 'cases (12 pieces per case)'. "
    "If the document gives no basis to determine the unit, use 'unspecified'. "
    "Always write units in English."
    "\nBusiness rule: if the document's store information contains "
    "'KW_DC1_Sanad', quantities are in pieces; record the unit as 'pieces'."
    "\nSplit the fields by document section: everything above the line-item table "
    "belongs in header_fields, everything below it (totals, terms, notes, "
    "signatures) belongs in footer_fields. Report the customer-provided order "
    "number in order_number exactly as written."
    "\nAlso fill these top-level fields exactly as written in the document, with "
    "an empty string when the document does not contain them:"
    "\n- customer_name: the customer / association / company the order is "
    "addressed to (e.g. 'جمعية مدينة سعد التعاونية')."
    "\n- branch: the branch / delivery site / location line (e.g. "
    "'الي موقع 18 - فرع قطعة (9ج)') as written in the header or 'to' line."
    "\n- order_date: the order / document date."
    "\n- delivery_date: the delivery / supply date (e.g. 'رقم التزويد: 2026-11-12')."
    "\n- discount_free_instructions: any instructions about discounts or "
    "free-of-cost goods, verbatim (e.g. '5% خصم من الحساب + 8% مجاني "
    "جرد 2026 بشعار بعد التسليم'). Empty string if none."
)


def transcribe_document(
    client: Mistral, file_name: str, content: bytes
) -> Transcription:
    uploaded = client.files.upload(
        file={"file_name": file_name, "content": content},
        purpose="ocr",
    )

    signed_url = client.files.get_signed_url(file_id=uploaded.id)

    ocr_response = client.ocr.process(
        model="mistral-ocr-latest",
        document=DocumentURLChunk(document_url=signed_url.url),
        document_annotation_format=response_format_from_pydantic_model(
            DocumentAnnotation
        ),
        document_annotation_prompt=DOCUMENT_ANNOTATION_PROMPT,
        include_image_base64=False,
    )

    pages = [
        {"index": page.index, "markdown": page.markdown or ""}
        for page in (ocr_response.pages or [])
    ]

    # Mistral OCR can emit identical Arabic tables in mirrored column order on
    # different pages; align every page to the first item table's order.
    canonicalize_table_columns(pages)

    annotation = ocr_response.document_annotation
    if isinstance(annotation, str):
        annotation = json.loads(annotation)

    return Transcription(
        id=uploaded.id,
        file_name=file_name,
        page_count=len(pages),
        pages=pages,
        annotation=annotation,
        created_at=datetime.now(timezone.utc).isoformat(),
    )
