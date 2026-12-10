import base64
import csv
import io
import json
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

from mistralai import DocumentURLChunk, ImageURLChunk, Mistral
from mistralai.extra import response_format_from_pydantic_model

from .csv_convert import (
    _has_digit,
    _markdown_table_rows,
    canonicalize_table_columns,
    merge_missing_columns,
    transcription_to_csv,
)
from .models import DocumentAnnotation, Transcription, TranscriptionPage

# A rendered page darker than this fraction is considered a blank scan page
# (copier produced an empty sheet) and is skipped by the image retry pass.
_BLANK_INK_FRACTION = 0.02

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


def _data_row_count(markdown: str) -> int:
    rows = _markdown_table_rows(markdown) or []
    return sum(1 for row in rows if any(_has_digit(value) for value in row.values()))


def _row_scores(file_name: str, pages: list[dict], annotation) -> tuple[int, int]:
    """(item rows, rows carrying a case/piece quantity) for the given pages."""
    transcription = Transcription(
        id="probe",
        file_name=file_name,
        page_count=len(pages),
        pages=[
            TranscriptionPage(index=page["index"], markdown=page["markdown"])
            for page in pages
        ],
        annotation=annotation,
        created_at="",
    )
    csv_text = transcription_to_csv(transcription)
    rows = list(csv.DictReader(io.StringIO(csv_text)))
    qty_rows = sum(
        1
        for row in rows
        if (row.get("case_quantity") or "").strip()
        or (row.get("piece_quantity") or "").strip()
    )
    return len(rows), qty_rows


def _items_row_count(file_name: str, pages: list[dict], annotation) -> int:
    return _row_scores(file_name, pages, annotation)[0]


def _render_pdf_pages(content: bytes, dpi: int = 200) -> list[tuple[bytes, float]]:
    """Render each PDF page to PNG, returning (png, ink_fraction) per page.

    Returns an empty list when pymupdf is unavailable or the file is not a PDF.
    """
    try:
        import pymupdf
    except ImportError:
        return []
    try:
        doc = pymupdf.open(stream=content, filetype="pdf")
    except Exception:
        return []
    try:
        rendered = []
        for page in doc:
            pix = page.get_pixmap(dpi=dpi)
            gray = page.get_pixmap(dpi=72, colorspace=pymupdf.csGRAY)
            dark = sum(1 for byte in gray.samples if byte < 200)
            ink = dark / len(gray.samples) if gray.samples else 0.0
            rendered.append((pix.tobytes("png"), ink))
        return rendered
    finally:
        doc.close()


def _retry_pages_as_images(
    client: Mistral,
    content: bytes,
    pages: list[dict],
    file_name: str,
    annotation,
    timings: dict[str, float] | None = None,
) -> bool:
    """Re-OCR poor pages as high-DPI images.

    A page is a retry candidate when the PDF pass read no item rows at all
    (low-quality scans make mistral-ocr hallucinate junk rows) or when it
    read item rows but not a single quantity — the scan dropped a whole
    column group, e.g. the co-op orders' الكميات المطلوبة on every page but
    the first. A clean 200-dpi render often reads better. A page's markdown
    is replaced only when the image pass scores strictly better on
    (item rows, quantity rows) — equal rows with more quantity-bearing rows
    also wins when the original carried no quantities — so this can only
    improve things. Blank scan pages (ink under the threshold) are skipped.

    The per-page OCR API calls are independent, so they run in parallel
    (scanned multi-page orders otherwise pay one full API round trip per
    page, sequentially). Results are applied in page order afterwards, so
    the merge/scoring logic is unchanged.
    """
    retry_started = time.perf_counter()

    def finish_timing(retried: int, changed: bool) -> bool:
        if timings is not None:
            timings["retry_ocr_seconds"] = round(
                time.perf_counter() - retry_started, 3
            )
            timings["retry_pages"] = float(retried)
        return changed

    rendered = _render_pdf_pages(content)
    if not rendered:
        return finish_timing(0, False)

    # Phase 1: pick the pages worth re-OCRing.
    candidates: list[tuple[int, int, str]] = []  # (position, page index, data uri)
    page_scores: dict[int, tuple[int, int]] = {}
    for position, page in enumerate(pages):
        index = page["index"]
        if index < 0 or index >= len(rendered):
            continue
        try:
            original_score = _row_scores(file_name, [page], annotation)
        except Exception:
            continue
        rows, qty_rows = original_score
        if rows > 0 and qty_rows > 0:
            continue  # healthy page — no retry needed
        png, ink = rendered[index]
        if ink < _BLANK_INK_FRACTION:
            continue
        data_uri = "data:image/png;base64," + base64.b64encode(png).decode()
        candidates.append((position, index, data_uri))
        page_scores[position] = original_score

    if not candidates:
        return finish_timing(0, False)

    # Phase 2: OCR all candidate pages in parallel.
    def ocr_page(data_uri: str) -> str | None:
        try:
            retry = client.ocr.process(
                model="mistral-ocr-latest",
                document=ImageURLChunk(image_url=data_uri),
                include_image_base64=False,
            )
        except Exception:
            return None
        retry_pages = retry.pages or []
        if not retry_pages:
            return None
        return retry_pages[0].markdown or ""

    workers = min(4, len(candidates))
    with ThreadPoolExecutor(max_workers=workers) as pool:
        image_markdowns = list(
            pool.map(ocr_page, [data_uri for _, _, data_uri in candidates])
        )

    # Phase 3: apply the results in page order (merge preferred, replace
    # fallback — unchanged logic).
    changed = False
    retried = 0
    for (position, _index, _data_uri), markdown in zip(
        candidates, image_markdowns
    ):
        if markdown is None:
            continue
        retried += 1
        page = pages[position]
        rows, qty_rows = page_scores[position]
        # Prefer a surgical merge: the PDF pass usually reads the Arabic
        # text, prices and totals cleanly and only loses a whole column
        # group (e.g. the co-op orders' الكميات المطلوبة), while the image
        # pass recovers the numbers but garbles the text and shifts the
        # money columns. Keep the original table and graft the missing
        # quantity columns onto it, matched row by row on barcode /
        # item code. Fall back to whole-page replacement when no confident
        # merge exists.
        if rows > 0:
            merged = None
            try:
                merged = merge_missing_columns(page["markdown"], markdown)
            except Exception:
                merged = None
            if merged is not None:
                candidate = dict(page, markdown=merged)
                try:
                    m_rows, m_qty = _row_scores(file_name, [candidate], annotation)
                    if m_rows >= rows - 2 and m_qty > qty_rows:
                        page["markdown"] = merged
                        changed = True
                        continue
                except Exception:
                    pass
        original = dict(page, markdown=markdown)
        try:
            image_score = _row_scores(file_name, [original], annotation)
            img_rows, img_qty = image_score
            orig_rows, orig_qty = rows, qty_rows
            better = img_rows > orig_rows or (
                img_qty > orig_qty and img_rows >= orig_rows - 2
            )
        except Exception:
            better = False
        if better:
            page["markdown"] = markdown
            changed = True
    return finish_timing(retried, changed)


def slice_pdf_pages(
    content: bytes, start: int, end: int
) -> tuple[bytes, int, int, int] | None:
    """Return a new PDF holding only pages start..end (1-based, inclusive).

    Returns ``(sliced_bytes, first_page, last_page, original_page_count)``.
    Returns ``None`` when pymupdf is unavailable or the input is not a PDF
    (the caller should then transcribe the whole file). Raises ``ValueError``
    when the requested range is empty or outside the document.
    """
    try:
        import pymupdf
    except ImportError:
        return None
    try:
        doc = pymupdf.open(stream=content, filetype="pdf")
    except Exception:
        return None
    try:
        total = doc.page_count
        first = max(1, start)
        last = min(total, end)
        if total < 1 or first > last:
            raise ValueError(
                f"Invalid page range {start}-{end} for a {total}-page document."
            )
        out = pymupdf.open()
        try:
            out.insert_pdf(doc, from_page=first - 1, to_page=last - 1)
            return out.tobytes(), first, last, total
        finally:
            out.close()
    finally:
        doc.close()


def transcribe_document(
    client: Mistral,
    file_name: str,
    content: bytes,
    timings: dict[str, float] | None = None,
) -> Transcription:
    # Upload + signed-URL round trips sit between the endpoint's
    # preprocess timer and the OCR timer, so record them separately:
    # for large scans this is seconds of wall time that used to be
    # invisible in the reported breakdown.
    upload_started = time.perf_counter()
    uploaded = client.files.upload(
        file={"file_name": file_name, "content": content},
        purpose="ocr",
    )

    signed_url = client.files.get_signed_url(file_id=uploaded.id)
    if timings is not None:
        timings["upload_seconds"] = round(time.perf_counter() - upload_started, 3)

    ocr_started = time.perf_counter()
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

    # Wall time of the main Mistral OCR API call (transcription + document
    # annotation). Image-retry passes report their own timings.
    if timings is not None:
        timings["ocr_seconds"] = round(time.perf_counter() - ocr_started, 3)

    # If the PDF pass produced no item rows at all (e.g. a poor scan where the
    # item table came back as junk), or read rows but lost every quantity
    # column (co-op orders where the scan drops the الكميات المطلوبة group on
    # later pages), retry the affected pages as high-DPI images.
    try:
        if any(
            rows == 0 or qty_rows == 0
            for rows, qty_rows in (
                _row_scores(file_name, [page], annotation) for page in pages
            )
        ):
            _retry_pages_as_images(
                client, content, pages, file_name, annotation, timings
            )
    except Exception:
        pass

    # Mistral OCR can emit identical Arabic tables in mirrored column order on
    # different pages; align every page to the first item table's order.
    canonicalize_table_columns(pages)

    return Transcription(
        id=uploaded.id,
        file_name=file_name,
        page_count=len(pages),
        pages=pages,
        annotation=annotation,
        created_at=datetime.now(timezone.utc).isoformat(),
    )
