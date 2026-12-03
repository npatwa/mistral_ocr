from pydantic import BaseModel, Field


class KeyInformation(BaseModel):
    field: str = Field(description="Name of the extracted field, e.g. 'total_amount'.")
    value: str = Field(description="Value of the extracted field as written in the document.")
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
    key_information: list[KeyInformation] = Field(
        description=(
            "Important structured fields extracted from the document, "
            "such as names, dates, amounts, identifiers."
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
    created_at: str


ALLOWED_SUFFIXES = {".pdf", ".png", ".jpg", ".jpeg", ".webp", ".gif"}


def is_supported_file(filename: str) -> bool:
    suffix = "." + filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    return suffix in ALLOWED_SUFFIXES
