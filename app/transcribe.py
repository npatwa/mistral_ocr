import json
from datetime import datetime, timezone

from mistralai import DocumentURLChunk, Mistral
from mistralai.extra import response_format_from_pydantic_model

from .models import DocumentAnnotation, Transcription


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
