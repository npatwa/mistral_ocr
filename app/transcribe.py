import json
from datetime import datetime, timezone

from mistralai import DocumentURLChunk, Mistral
from mistralai.extra import response_format_from_pydantic_model

from .models import DocumentAnnotation, Transcription

DOCUMENT_ANNOTATION_PROMPT = (
    "Extract each key field with its exact value and its unit of measure. "
    "Quantities may be expressed in different units in different documents, "
    "for example pieces, cases, boxes or cartons. Use the document's own labels, "
    "column headers (e.g. 'Qty', 'UOM', 'Units', 'No. of Cases') and packaging or "
    "packing-list notes to decide whether a quantity is in pieces, cases or another "
    "unit. If the quantity is in cases and the number of pieces per case is stated, "
    "record the unit as e.g. 'cases (12 pieces per case)'. If the document gives no "
    "basis to determine the unit, use 'unspecified'."
    "\nBusiness rule: if the document's store information contains "
    "'KW_DC1_Sanad', quantities are in pieces; record the unit as 'pieces'."
    "\nSplit the fields by document section: everything above the line-item table "
    "belongs in header_fields, everything below it (totals, terms, notes, "
    "signatures) belongs in footer_fields. Report the customer-provided order "
    "number in order_number exactly as written."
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
