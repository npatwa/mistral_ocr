import base64
import csv
import io
import json
import logging
import os
import re
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

from mistralai.client import Mistral
from mistralai.extra import response_format_from_pydantic_model

from .csv_convert import (
    ARABIC_RE,
    _has_digit,
    _markdown_table_rows,
    canonicalize_table_columns,
    merge_missing_columns,
    transcription_to_csv,
)
from . import confidence
from . import proforma
from .customer_profile import activate, deactivate
from .models import DocumentAnnotation, Transcription, TranscriptionPage

logger = logging.getLogger("mistral-doc-app")

# A rendered page darker than this fraction is considered a blank scan page
# (copier produced an empty sheet) and is skipped by the image retry pass.
_BLANK_INK_FRACTION = 0.02

# A page whose barcode/item-code anchor rate falls this far below the
# document's best page is flagged as a suspect read and retried as a
# high-DPI image even though it produced rows and quantities (scanned-down
# pages: OCR reads them marginally, losing the dense digit runs first).
_ANCHOR_RATE_GAP = 0.25
# The document-relative comparison only applies when the best page anchors
# most of its rows; documents without barcodes/codes are never flagged.
_ANCHOR_RATE_MIN = 0.6

# OCR model selection. Both passes default to the moving mistral-ocr-latest
# alias; pin them from .env to a versioned ID, or split generations to cut
# cost - e.g. MISTRAL_OCR_MODEL=mistral-ocr-2512 (OCR 3, $2/1k pages,
# $3/1k annotated) for the main pass while the poor-scan image retry keeps
# the newest model for the hard pages. The two variables are independent:
# setting only MISTRAL_OCR_MODEL leaves the retry on the alias. Read at
# call time because load_dotenv() runs after this module is imported.
def _main_ocr_model() -> str:
    return os.environ.get("MISTRAL_OCR_MODEL", "mistral-ocr-latest")


def _retry_ocr_model() -> str:
    return os.environ.get("MISTRAL_OCR_RETRY_MODEL", "mistral-ocr-latest")


# Confidence-score granularity requested from the OCR API (OCR 4.x only).
# "page" returns average/minimum confidence per page; "block" and "word"
# return progressively finer scores. An empty value or "off" disables the
# request (response pages carry no confidence_scores at all).
def _confidence_granularity() -> str | None:
    raw = (os.environ.get("MISTRAL_OCR_CONFIDENCE_GRANULARITY", "page") or "").strip().lower()
    if raw in ("", "off", "none", "disabled"):
        return None
    if raw in ("page", "block", "word"):
        return raw
    return "page"


def _weaker(a: float | None, b: float | None) -> float | None:
    """The lower of two confidence scores, tolerating missing entries."""
    if a is None:
        return b
    if b is None:
        return a
    return min(a, b)

# Issuer keywords: a header (letterhead) line naming the company /
# association that issues the purchase order. Arabic: شركة (company),
# جمعية (co-op society), مؤسسة (establishment), تعاونية (cooperative),
# التجارية (commercial)...
_ISSUER_KEYWORD_RE = re.compile(
    r"شركة|جمعية|مؤسسة|تعاونية|التجارية"
    r"|\b(?:company|co|corp|corporation|inc|llc|trading|contracting|"
    r"establishment|enterprise|hypermarket|supermarket|market|center|"
    r"centre|group|union|society|store|stores)\b",
    re.IGNORECASE,
)

# Letterhead lines that merely carry contact details, never the name.
_HEADER_NOISE_RE = re.compile(
    r"\btel\b|\bfax\b|telephone|تليفون|فاكس"
    r"|p\.?\s*o\.?\s*box|ص\.?\s*ب|email|@|www\.|https?://",
    re.IGNORECASE,
)


def _header_customer(page_markdown: str, language: str = "") -> str:
    """Best-guess issuing customer name from the page-1 header text.

    Deterministic fallback used only when the document annotation leaves
    ``customer_name`` empty: scan the free-text lines before the first
    markdown table (the letterhead area) for a line naming the issuing
    company / association. Contact-detail lines and logo image markers are
    ignored; when the document language is known, a candidate written in
    that language wins (Arabic PO -> Arabic name, English PO -> English
    name).
    """
    header_lines: list[str] = []
    for line in page_markdown.splitlines():
        if line.lstrip().startswith("|"):
            break  # first table row: the letterhead area ended
        header_lines.append(line)
    want_arabic = bool(language) and language.strip().lower().startswith("ar")
    best, best_key = "", (0, 0)
    for line in header_lines:
        text = line.strip().lstrip("#").strip()
        if not text or text.startswith("["):
            continue  # image markers such as "[Non-Text]" / "[Extracted image: ...]"
        if ":" in text:
            # "label : value" info lines (موقع التوريد : ...,
            # Tel: ...) are never the letterhead name.
            continue
        if _HEADER_NOISE_RE.search(text) or not _ISSUER_KEYWORD_RE.search(text):
            continue
        score = 1 + (1 if bool(ARABIC_RE.search(text)) == want_arabic else 0)
        letters = sum(1 for ch in text if ch.isalpha())
        key = (score, min(letters, 60))
        if key > best_key:
            best, best_key = text, key
    return best


def _apply_header_customer_fallback(annotation, pages: list[dict]) -> str:
    """Fill an empty annotation customer_name from the page-1 letterhead.

    Mutates the annotation in place (dict or ``DocumentAnnotation``) and
    returns the effective customer name for profile activation / history.
    """
    customer = (
        annotation.get("customer_name", "")
        if isinstance(annotation, dict)
        else (getattr(annotation, "customer_name", "") or "")
    )
    if (customer or "").strip() or not pages:
        return (customer or "").strip()
    language = (
        annotation.get("language", "")
        if isinstance(annotation, dict)
        else (getattr(annotation, "language", "") or "")
    )
    fallback = _header_customer(pages[0].get("markdown", "") or "", language or "")
    if fallback:
        if isinstance(annotation, dict):
            annotation["customer_name"] = fallback
        else:
            try:
                annotation.customer_name = fallback
            except Exception:
                pass
        return fallback
    return ""


# Kept short on purpose: the annotation JSON is generated inside the same
# ocr.process call as the page transcription, so prompt and schema size add
# directly to the OCR step's wall time. Only the fields consumed by the
# header CSV are requested.
DOCUMENT_ANNOTATION_PROMPT = (
    "The document may be in Arabic or any language. Fill these top-level fields "
    "exactly as written in the document, with an empty string when the document "
    "does not contain them. customer_name is the company / association that "
    "ISSUES the purchase order, read from the letterhead in the header of the "
    "first page, in the document's own language (an Arabic document gives the "
    "Arabic name, an English document the English name); it is the store or "
    "buyer, never the supplier or recipient the order is sent to:"
)


def _data_row_count(markdown: str) -> int:
    rows = _markdown_table_rows(markdown) or []
    return sum(1 for row in rows if any(_has_digit(value) for value in row.values()))


def _row_scores(file_name: str, pages: list[dict], annotation) -> tuple[int, int, int]:
    """(item rows, quantity rows, anchored rows) for the given pages.

    Anchored rows carry a barcode or an item code - the unambiguous digit
    runs a garbled scan loses first, and the keys the row-merge and the
    text-layer rescue match on.
    """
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
    anchored_rows = sum(
        1
        for row in rows
        if (row.get("barcode") or "").strip() or (row.get("item_code") or "").strip()
    )
    return len(rows), qty_rows, anchored_rows


def _suspect_page_positions(
    scores: list[tuple[int, int, int]],
) -> set[int]:
    """Positions of pages whose read is suspect despite producing rows.

    A scanned-down (or blurred) page is often read *marginally*: item rows
    and some quantities come back, so the rows==0/qty_rows==0 triggers
    never fire, but the barcode/item-code digit runs - the anchors every
    later repair step matches on - are lost on most rows. Compare each
    page's anchor rate against the document's best page: a large gap means
    the page deserves an image-pass retry, which can only be accepted when
    it scores strictly better. Documents without barcodes/codes (best rate
    low everywhere) are never flagged.
    """
    rates: list[float | None] = []
    best = 0.0
    for rows, _qty, anchored in scores:
        if rows <= 0:
            rates.append(None)
            continue
        rate = anchored / rows
        rates.append(rate)
        best = max(best, rate)
    if best < _ANCHOR_RATE_MIN:
        return set()
    return {
        position
        for position, rate in enumerate(rates)
        if rate is not None and rate <= best - _ANCHOR_RATE_GAP
    }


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
    page_confidences: list[float | None] | None = None,
    suspect_positions: set[int] | None = None,
) -> bool:
    """Re-OCR poor pages as high-DPI images.

    A page is a retry candidate when the PDF pass read no item rows at all
    (low-quality scans make mistral-ocr hallucinate junk rows), when it
    read item rows but not a single quantity — the scan dropped a whole
    column group, e.g. the co-op orders' الكميات المطلوبة on every page but
    the first — or when it is flagged as a suspect read by
    ``_suspect_page_positions`` (scanned-down pages read marginally: rows
    come back but the barcode/item-code anchors are lost on most rows). A
    clean 200-dpi render often reads better. A page's markdown
    is replaced only when the image pass scores strictly better on
    (item rows, quantity rows, anchored rows) — equal rows with more
    quantity-bearing rows also win when the original carried no quantities
    — so this can only improve things. Blank scan pages (ink under the
    threshold) are skipped.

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
        rows, qty_rows, anchored_rows = original_score
        if (
            rows > 0
            and qty_rows > 0
            and position not in (suspect_positions or set())
        ):
            continue  # healthy page — no retry needed
        png, ink = rendered[index]
        if ink < _BLANK_INK_FRACTION:
            continue
        data_uri = "data:image/png;base64," + base64.b64encode(png).decode()
        candidates.append((position, index, data_uri))
        page_scores[position] = original_score

    if not candidates:
        return finish_timing(0, False)

    if suspect_positions:
        flagged = sorted(index + 1 for position, index, _ in candidates if position in suspect_positions)
        if flagged:
            logger.warning(
                "%s: page(s) %s read with most barcode/item-code anchors missing "
                "(scanned-down or blurred page); retrying as high-DPI images",
                file_name,
                ", ".join(str(n) for n in flagged),
            )

    # Phase 2: OCR all candidate pages in parallel.
    def ocr_page(data_uri: str) -> str | None:
        try:
            retry = client.ocr.process(
                model=_retry_ocr_model(),
                document={"type": "image_url", "image_url": data_uri},
                include_image_base64=False,
                # Score the retry pass too: pages whose content is replaced
                # or merged should carry the confidence of what replaced
                # them, not the confidence of the discarded PDF pass.
                include_blocks=True,
                confidence_scores_granularity=_confidence_granularity(),
            )
        except Exception:
            return None
        retry_pages = retry.pages or []
        if not retry_pages:
            return None
        return (
            retry_pages[0].markdown or "",
            confidence.extract_page_confidence(retry_pages[0]),
        )

    workers = min(4, len(candidates))
    with ThreadPoolExecutor(max_workers=workers) as pool:
        image_results = list(
            pool.map(ocr_page, [data_uri for _, _, data_uri in candidates])
        )

    # Phase 3: apply the results in page order (merge preferred, replace
    # fallback — unchanged logic).
    changed = False
    retried = 0
    for (position, _index, _data_uri), (markdown, retry_confidence) in zip(
        candidates, image_results
    ):
        if markdown is None:
            continue
        retried += 1
        page = pages[position]
        rows, qty_rows, anchored_rows = page_scores[position]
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
                    m_rows, m_qty, _m_anchored = _row_scores(
                        file_name, [candidate], annotation
                    )
                    if m_rows >= rows - 2 and m_qty > qty_rows:
                        page["markdown"] = merged
                        # The merged page mixes PDF-pass and image-pass
                        # output: carry the weaker of the two scores so a
                        # shaky image pass cannot inflate the page's
                        # reported confidence.
                        if page_confidences is not None:
                            page_confidences[position] = _weaker(
                                page_confidences[position], retry_confidence
                            )
                        changed = True
                        continue
                except Exception:
                    pass
        original = dict(page, markdown=markdown)
        try:
            image_score = _row_scores(file_name, [original], annotation)
            img_rows, img_qty, img_anchored = image_score
            orig_rows, orig_qty, orig_anchored = rows, qty_rows, anchored_rows
            better = (
                img_rows > orig_rows
                or (img_qty > orig_qty and img_rows >= orig_rows - 2)
                # Suspect reads lose the barcode/item-code anchors while
                # keeping rows and quantities; accept the image pass when it
                # recovers those anchors without losing either.
                or (
                    img_anchored > orig_anchored
                    and img_rows >= orig_rows - 2
                    and img_qty >= orig_qty
                )
            )
        except Exception:
            better = False
        if better:
            page["markdown"] = markdown
            if page_confidences is not None:
                page_confidences[position] = retry_confidence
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


def _pdf_text_layer(content: bytes) -> list[str] | None:
    """Per-page raw text-layer text of a PDF, or None when unavailable.

    Scanned co-op POs often embed a text layer whose barcode digits
    survive even when the OCR pass drops them from the item-name cell
    (13C173: every EAN missing from the markdown, all of them present in
    the layer). The items-CSV conversion reads barcodes from this as a
    last resort, so capture it alongside the OCR result. Any failure
    (non-PDF upload, corrupt file, missing pymupdf) simply returns None
    and the conversion behaves as before.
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
        return [(doc[i].get_text() or "") for i in range(doc.page_count)]
    except Exception:
        return None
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
        model=_main_ocr_model(),
        # SDK 2.x: chunks are passed as plain dicts (the SDK's own examples
        # do the same); DocumentURLChunk no longer exists at the top level.
        document={"type": "document_url", "document_url": signed_url.url},
        document_annotation_format=response_format_from_pydantic_model(
            DocumentAnnotation
        ),
        document_annotation_prompt=DOCUMENT_ANNOTATION_PROMPT,
        include_image_base64=False,
        # Confidence scores (OCR 4.x only - older model generations do not
        # return them): page-level average/minimum per page, used to signal
        # transcription reliability in the UI.
        include_blocks=True,
        confidence_scores_granularity=_confidence_granularity(),
    )

    pages = [
        {"index": page.index, "markdown": page.markdown or ""}
        for page in (ocr_response.pages or [])
    ]

    # Per-page OCR confidence (average score) aligned with ``pages`` by list
    # position; entries are None when the API returned no score (confidence
    # disabled, older model generation, or unexpected shape).
    page_confidences: list[float | None] = [
        confidence.extract_page_confidence(page) for page in (ocr_response.pages or [])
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
    # later pages), retry the affected pages as high-DPI images. The retry
    # merge and the mirrored-table canonicalization both re-map column
    # labels, so run them under the issuing customer's layout profile.
    annotation_customer = (
        annotation.get("customer_name", "")
        if isinstance(annotation, dict)
        else (getattr(annotation, "customer_name", "") or "")
    ).strip()
    if not annotation_customer:
        # The annotation model missed the letterhead: fall back to reading
        # the issuing customer's name from the page-1 header text.
        annotation_customer = _apply_header_customer_fallback(annotation, pages)
    profile_tokens = activate(annotation_customer or "")
    try:
        try:
            page_scores = [
                _row_scores(file_name, [page], annotation) for page in pages
            ]
            # Suspect reads: pages that produced rows and quantities but lost
            # the barcode/item-code anchors the rest of the document carries
            # (the scanned-down-page failure mode). They join the empty and
            # qty-less pages as image-retry candidates.
            suspect_positions = _suspect_page_positions(page_scores)
            if suspect_positions or any(
                rows == 0 or qty_rows == 0 for rows, qty_rows, _ in page_scores
            ):
                _retry_pages_as_images(
                    client, content, pages, file_name, annotation, timings,
                    page_confidences,
                    suspect_positions=suspect_positions,
                )
        except Exception:
            pass

        # Mistral OCR can emit identical Arabic tables in mirrored column order on
        # different pages; align every page to the first item table's order.
        canonicalize_table_columns(pages)
    finally:
        deactivate(profile_tokens)

    # Proforma rule: pages headed طلب تزويد are supply requests, not
    # purchase orders. Flag them here; the CSV conversion excludes their
    # rows and the UI tells the user. The page stays in the raw transcript
    # so the flag can be verified against the source.
    text_layer = _pdf_text_layer(content)
    proforma_pages = proforma.find_proforma_pages(pages, text_layer)
    proforma.log_proforma_skip(file_name, proforma_pages)

    return Transcription(
        id=uploaded.id,
        file_name=file_name,
        page_count=len(pages),
        pages=pages,
        annotation=annotation,
        created_at=datetime.now(timezone.utc).isoformat(),
        text_layer=text_layer,
        ocr_confidence=confidence.aggregate_confidences(
            [
                (score, len((pages[i].get("markdown") or "")))
                for i, score in enumerate(page_confidences)
                if score is not None
            ]
        ),
        page_confidences=page_confidences,
        proforma_pages=proforma_pages,
    )
