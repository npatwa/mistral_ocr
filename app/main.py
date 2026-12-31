import csv
import hashlib
import hmac
import io
import json
import logging
import os
import re
import secrets
import time
from contextlib import asynccontextmanager
from pathlib import Path

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("mistral-doc-app")

from dotenv import load_dotenv
from fastapi import Depends, FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from mistralai.client import Mistral
from mistralai.client.errors.sdkerror import SDKError

from .customer_profile import detect_customer_key
from .csv_convert import (
    csv_base_name,
    transcription_to_csv,
    transcription_to_header_csv,
)
from . import regression
from . import review
from . import confidence as ocr_confidence_mod
from .translate import translate_transcription
from .models import is_supported_file
from .transcribe import slice_pdf_pages, transcribe_document

load_dotenv()

port = int(os.environ.get("PORT", "3000"))
api_key = os.environ.get("MISTRAL_API_KEY")
if not api_key:
    raise SystemExit(
        "MISTRAL_API_KEY is not set. Copy .env.example to .env and add your key "
        "from https://console.mistral.ai"
    )

client = Mistral(api_key=api_key)
transcriptions: dict[str, object] = {}

# Persistent record of every transcribed file (and page range) so the UI can
# warn when the same pages are submitted again, even after a restart.
HISTORY_FILE = Path("transcription_history.json")

# Every transcription is archived on disk: the original PDF, the generated
# CSVs and the user's 1-5 quality ratings live in one folder per
# transcription so the documents with low-rated output can later be fed
# back into transcription improvements.
STORE_DIR = Path(os.environ.get("TRANSCRIPTION_STORE_DIR", "transcription_store"))


def _safe_component(name: str) -> str:
    """Filesystem-safe version of an uploaded file name.

    Keeps letters (including Arabic), digits, dot, dash and underscore so
    archived uploads stay recognizable; only characters that are unsafe
    across file systems are replaced.
    """
    cleaned = re.sub(r"[^\w.-]+", "_", name, flags=re.UNICODE).strip("._")
    return (cleaned[-80:] or "upload")


def _store_dir(transcription_id: str) -> Path:
    directory = STORE_DIR / _safe_component(transcription_id)
    directory.mkdir(parents=True, exist_ok=True)
    return directory


def _store_generated_csv(store: Path, file_name: str, content: str) -> None:
    """Keep a generated CSV next to the archived original upload so the
    transcription quality can be reviewed (and improved) later, whether or
    not the user ever downloads it."""
    try:
        csv_path = store / _safe_component(file_name)
        if not csv_path.exists() or csv_path.read_text(encoding="utf-8") != content:
            csv_path.write_text(content, encoding="utf-8")
    except OSError as error:
        logger.warning("Could not store generated CSV: %s", error)


def _transcript_markdown(transcription) -> str:
    """The raw per-page transcribed markdown, one `--- Page N ---` section
    per transcribed page. N is the page's number in the *source* document,
    so page-range transcriptions are still reviewable in context."""
    first = transcription.page_start or 1
    sections = [
        f"--- Page {first + page.index} ---\n\n{(page.markdown or '').strip()}"
        for page in transcription.pages
    ]
    return "\n\n".join(sections) + "\n"


def _archive_transcript(store: Path, transcription) -> None:
    """Save the transcribed markdown next to the archived original upload
    (it otherwise lives only in memory and is lost when the server exits)."""
    try:
        (store / "transcript.md").write_text(
            _transcript_markdown(transcription), encoding="utf-8"
        )
    except OSError as error:
        logger.warning("Could not save transcribed markdown: %s", error)


def _read_metadata(store: Path) -> dict:
    try:
        data = json.loads((store / "metadata.json").read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _write_metadata(store: Path, metadata: dict) -> None:
    try:
        (store / "metadata.json").write_text(
            json.dumps(metadata, ensure_ascii=False, indent=2), encoding="utf-8"
        )
    except OSError as error:
        logger.warning("Could not save transcription metadata: %s", error)


def _update_history(transcription_id: str, update: dict) -> dict | None:
    """Merge `update` into the history entry with this transcription id."""
    entries = _load_history()
    for entry in entries:
        if entry.get("transcription_id") == transcription_id:
            entry.update(update)
            try:
                HISTORY_FILE.write_text(
                    json.dumps(entries, ensure_ascii=False, indent=2),
                    encoding="utf-8",
                )
            except OSError as error:
                logger.warning("Could not update transcription history: %s", error)
            return entry
    return None


def _load_history() -> list[dict]:
    try:
        data = json.loads(HISTORY_FILE.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except (OSError, ValueError):
        return []


def _record_history(entry: dict) -> None:
    entries = _load_history()
    entries.append(entry)
    try:
        HISTORY_FILE.write_text(
            json.dumps(entries, ensure_ascii=False, indent=2), encoding="utf-8"
        )
    except OSError as error:
        logger.warning("Could not save transcription history: %s", error)


@asynccontextmanager
async def lifespan(_: FastAPI):
    yield


app = FastAPI(lifespan=lifespan)


@app.exception_handler(Exception)
async def unhandled_error(_: Request, error: Exception):
    """Return every unhandled exception as JSON, and log the traceback.

    FastAPI's default response body for these is the plain text "Internal
    Server Error", which the frontend cannot parse (it shows up in the
    browser as a confusing `Unexpected token 'I'` JSON error) and which
    hides the actual cause from the user.
    """
    logger.exception("Unhandled error: %s", error)
    return JSONResponse(status_code=500, content={"error": str(error)})


@app.get("/api/history")
def history():
    return {"history": _load_history()}


@app.post("/api/transcribe")
async def transcribe(
    file: UploadFile = File(...),
    page_start: int = Form(0),
    page_end: int = Form(0),
):
    if not file.filename or not is_supported_file(file.filename):
        raise HTTPException(
            status_code=400,
            detail="Unsupported file type. Use PDF, PNG, JPEG, WebP or GIF.",
        )

    # Stage timing 1/3 starts when the transcribe request (button press)
    # arrives and stops right before the Mistral OCR API is called.
    request_started = time.perf_counter()

    content = await file.read()
    original_bytes = content  # archived before any page-range slicing

    # Optional page range (PDF only): send just the selected pages to OCR.
    history_start = 1
    if (page_start or page_end) and file.filename.lower().endswith(".pdf"):
        try:
            sliced = slice_pdf_pages(content, page_start or 1, page_end or 1 << 30)
        except ValueError as error:
            raise HTTPException(status_code=400, detail=str(error))
        if sliced is not None:
            content, first, last, _total = sliced
            history_start = first
            transcription_page_start = first
            transcription_page_end = last
        else:
            transcription_page_start = None
            transcription_page_end = None
    else:
        transcription_page_start = None
        transcription_page_end = None

    timings: dict[str, float] = {}
    ocr_call_started = time.perf_counter()
    try:
        transcription = transcribe_document(client, file.filename, content, timings)
        transcription.page_start = transcription_page_start
        transcription.page_end = transcription_page_end
        timings["preprocess_seconds"] = round(ocr_call_started - request_started, 3)
        retry_note = (
            ", image retry on %d page(s) took %.1fs"
            % (timings["retry_pages"], timings["retry_ocr_seconds"])
            if timings.get("retry_pages")
            else ""
        )
        logger.info(
            "Transcribed %s: %d page(s) in %.1fs (upload %.1fs, OCR API time %.1fs%s)",
            file.filename,
            transcription.page_count,
            time.perf_counter() - request_started,
            timings.get("upload_seconds", 0.0),
            timings.get("ocr_seconds", 0.0),
            retry_note,
        )
    except SDKError as error:
        logger.error(
            "Transcription failed: %s %s", error.status_code, error.body
        )
        raise HTTPException(
            status_code=502,
            detail=f"Document transcription failed ({error.status_code}): {error.body}",
        )
    except Exception as error:
        # Connection drops, timeouts and other non-HTTP SDK failures used to
        # escape as an opaque 500 "Internal Server Error" that the browser
        # could not display. Surface the real reason instead.
        logger.exception("Transcription of %s failed", file.filename)
        raise HTTPException(
            status_code=502,
            detail=f"Document transcription failed: {error}",
        )

    try:
        transcription.translations = translate_transcription(client, transcription)
        if transcription.translations:
            logger.info("Translated Arabic content for %s", file.filename)
    except (SDKError, ValueError) as error:
        logger.warning("Translation pass skipped: %s", error)
    # Stage timing 3/3: converting the transcribed markdown/JSON to the
    # fixed-schema CSVs (run once here so the duration can be shown with the
    # result and both CSVs can be archived immediately; the download
    # endpoints regenerate the CSVs on demand).
    csv_started = time.perf_counter()
    layout_warnings: list[str] = []
    items_csv = transcription_to_csv(transcription, layout_warnings)
    header_csv = transcription_to_header_csv(transcription)
    timings["csv_seconds"] = round(time.perf_counter() - csv_started, 3)
    transcription.timings = timings
    transcription.layout_warnings = layout_warnings

    transcriptions[transcription.id] = transcription
    # Customer-layout identification: which profile (if any) matched the
    # store issuing the PO (from the document header). Unidentified
    # customers are flagged so
    # the user can add a row to customer_column_map.csv from the backend.
    annotation_customer = (
        (getattr(transcription.annotation, "customer_name", "") or "")
        if transcription.annotation
        else ""
    )
    customer_profile = detect_customer_key(annotation_customer)
    # OCR-reliability watch list: customers whose documents the OCR
    # persistently mis-reads are flagged for human review on every
    # transcription, and the flag is stored in the metadata/history so the
    # admin page can badge them.
    review_reason = review.match_review_customer(annotation_customer) or ""
    if review_reason:
        logger.warning(
            "Customer %r is on the OCR-reliability watch list (%s) - flag for human review",
            annotation_customer,
            review_reason,
        )
    transcription.needs_review = bool(review_reason)
    transcription.review_reason = review_reason
    # OCR confidence bucketing: thresholds are env-tunable so they can be
    # recalibrated against pinned regression baselines without a redeploy
    # of the frontend. An absent score (older OCR model, granularity
    # disabled) leaves the level empty and the UI hides the indicator.
    confidence_level = ocr_confidence_mod.confidence_level(
        transcription.ocr_confidence
    )
    if confidence_level == "low":
        logger.warning(
            "Low OCR confidence %.3f for %r - treat the transcription as unreliable",
            transcription.ocr_confidence,
            file.filename,
        )
    transcription.confidence_level = confidence_level
    if annotation_customer and not customer_profile:
        logger.warning(
            "Customer %r not found in customer_column_map.csv — default column interpretation used",
            annotation_customer,
        )
    history_entry = {
        "file_name": file.filename,
        "customer_name": annotation_customer,
        "customer_identified": bool(customer_profile),
        "customer_profile": customer_profile or "",
        "needs_review": bool(review_reason),
        "review_reason": review_reason,
        "proforma_pages": transcription.proforma_pages,
        "ocr_confidence": transcription.ocr_confidence,
        "confidence_level": confidence_level,
        "page_start": history_start,
        "page_end": history_start + transcription.page_count - 1,
        "page_count": transcription.page_count,
        "transcribed_at": transcription.created_at,
        "transcription_id": transcription.id,
        "timings": timings,
    }
    _record_history(history_entry)

    # Archive the original upload together with the transcribed markdown,
    # both generated CSVs and a metadata file for later quality review. The
    # upload is kept under its own (filesystem-safe) file name so the
    # archive folder is immediately recognizable; the bytes are exactly
    # what was uploaded (captured before any page-range slicing).
    try:
        store = _store_dir(transcription.id)
        (store / _safe_component(file.filename)).write_bytes(original_bytes)
        _archive_transcript(store, transcription)
        base_name = csv_base_name(transcription)
        _store_generated_csv(store, f"{base_name}_items.csv", items_csv)
        _store_generated_csv(store, f"{base_name}_header.csv", header_csv)
        _write_metadata(
            store,
            {
                "transcription_id": transcription.id,
                "file_name": file.filename,
                "customer_name": annotation_customer,
                "customer_identified": bool(customer_profile),
                "customer_profile": customer_profile or "",
                "needs_review": bool(review_reason),
                "review_reason": review_reason,
                "proforma_pages": transcription.proforma_pages,
                "ocr_confidence": transcription.ocr_confidence,
                "page_confidences": transcription.page_confidences,
                "confidence_level": confidence_level,
                "page_start": transcription_page_start,
                "page_end": transcription_page_end,
                "page_count": transcription.page_count,
                "transcribed_at": transcription.created_at,
                "timings": timings,
                "layout_warnings": layout_warnings,
                # Kept for the regression guard: reconstructing the
                # transcription from the archive needs the annotation
                # (customer-profile activation) and the PDF text layer
                # (barcode rescue).
                "annotation": (
                    transcription.annotation.model_dump()
                    if transcription.annotation else None
                ),
                "text_layer": transcription.text_layer,
                "ratings": {},
            },
        )
    except OSError as error:
        logger.warning("Could not archive upload: %s", error)
    return transcription


@app.get("/api/transcriptions/{transcription_id}/download")
def download(transcription_id: str, request: Request):
    transcription = transcriptions.get(transcription_id)
    if transcription is None:
        raise HTTPException(
            status_code=404,
            detail="Transcription not found. Upload the document again.",
        )

    part = request.query_params.get("part", "items")
    base_name = csv_base_name(transcription)
    if part in ("header", "summary"):
        csv_content = transcription_to_header_csv(transcription)
        file_name = f"{base_name}_header.csv"
    else:
        csv_content = transcription_to_csv(transcription)
        file_name = f"{base_name}_items.csv"

    # Keep the generated CSV next to the archived original PDF (it is also
    # archived at transcription time; this refreshes it if the CSV changed).
    _store_generated_csv(_store_dir(transcription_id), file_name, csv_content)

    return Response(
        content=csv_content,
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{file_name}"'},
    )


@app.get("/api/transcriptions/{transcription_id}/grid")
def csv_grid(transcription_id: str, request: Request):
    """One transcription's generated CSV as a JSON grid for the in-app viewer.

    Serves the same content as the download endpoint (items or header CSV)
    but parsed into columns + rows with Python's csv module, so the browser
    gets well-formed cells (quoted commas, embedded newlines) without
    having to re-implement CSV parsing client-side. The ultimate check of a
    transcription is the generated CSV itself, so the result page renders
    it as a spreadsheet instead of forcing a download to inspect it.
    """
    transcription = transcriptions.get(transcription_id)
    if transcription is None:
        raise HTTPException(
            status_code=404,
            detail="Transcription not found. Upload the document again.",
        )

    part = request.query_params.get("part", "items")
    base_name = csv_base_name(transcription)
    if part in ("header", "summary"):
        csv_content = transcription_to_header_csv(transcription)
        file_name = f"{base_name}_header.csv"
    else:
        csv_content = transcription_to_csv(transcription)
        file_name = f"{base_name}_items.csv"

    # Keep the generated CSV next to the archived original PDF, exactly as
    # the download endpoint does (refreshes the archive if the CSV changed).
    _store_generated_csv(_store_dir(transcription_id), file_name, csv_content)

    rows = list(csv.reader(io.StringIO(csv_content)))
    columns = rows[0] if rows else []
    data_rows = rows[1:] if rows else []
    # Normalize ragged rows so the table renderer never hits undefined cells.
    width = len(columns)
    data_rows = [row + [""] * (width - len(row)) for row in data_rows]

    return {
        "transcription_id": transcription_id,
        "part": "header" if part in ("header", "summary") else "items",
        "file_name": file_name,
        "columns": columns,
        "rows": data_rows,
        "row_count": len(data_rows),
    }


# --- Admin authentication -------------------------------------------------
#
# The document-management page is restricted: logging in with
# ADMIN_USERNAME / ADMIN_PASSWORD (.env) issues a signed, expiring session
# cookie which guards every /api/admin endpoint. The link to the page is
# not shown in the transcription UI; admins open /admin.html directly.
ADMIN_USERNAME = os.environ.get("ADMIN_USERNAME", "admin")
ADMIN_PASSWORD = os.environ.get("ADMIN_PASSWORD", "admin")
if os.environ.get("ADMIN_PASSWORD") is None:
    logger.warning(
        "ADMIN_PASSWORD is not set; the admin login falls back to the "
        "default password 'admin'. Set ADMIN_PASSWORD in .env."
    )
# Without an explicit ADMIN_SESSION_SECRET a fresh secret is drawn at
# startup, so sessions simply end whenever the server restarts.
_ADMIN_SESSION_SECRET = os.environ.get("ADMIN_SESSION_SECRET") or secrets.token_hex(32)
_ADMIN_COOKIE = "admin_session"
_ADMIN_SESSION_SECONDS = 12 * 60 * 60  # 12 hours


def _admin_token(expires: int) -> str:
    message = f"admin:{expires}".encode()
    signature = hmac.new(
        _ADMIN_SESSION_SECRET.encode(), message, hashlib.sha256
    ).hexdigest()
    return f"{expires}:{signature}"


def _valid_admin_token(token: str | None) -> bool:
    if not token or ":" not in token:
        return False
    expires_text, _, signature = token.partition(":")
    try:
        expires = int(expires_text)
    except ValueError:
        return False
    if expires < time.time():
        return False
    expected = hmac.new(
        _ADMIN_SESSION_SECRET.encode(),
        f"admin:{expires}".encode(),
        hashlib.sha256,
    ).hexdigest()
    return hmac.compare_digest(signature, expected)


def _require_admin(request: Request) -> None:
    """FastAPI dependency: reject unauthenticated admin API calls."""
    if not _valid_admin_token(request.cookies.get(_ADMIN_COOKIE)):
        raise HTTPException(status_code=401, detail="Admin login required.")


@app.post("/api/admin/login")
async def admin_login(request: Request):
    """Verify admin credentials and set the signed session cookie."""
    try:
        body = await request.json()
    except Exception:
        body = None
    if not isinstance(body, dict):
        raise HTTPException(status_code=400, detail="Body must be a JSON object.")
    username_ok = hmac.compare_digest(str(body.get("username", "")), ADMIN_USERNAME)
    password_ok = hmac.compare_digest(str(body.get("password", "")), ADMIN_PASSWORD)
    if not (username_ok and password_ok):
        raise HTTPException(status_code=401, detail="Invalid username or password.")
    expires = int(time.time()) + _ADMIN_SESSION_SECONDS
    response = JSONResponse({"ok": True})
    response.set_cookie(
        _ADMIN_COOKIE,
        _admin_token(expires),
        max_age=_ADMIN_SESSION_SECONDS,
        httponly=True,
        samesite="lax",
    )
    return response


@app.post("/api/admin/logout")
def admin_logout():
    """Clear the admin session cookie."""
    response = JSONResponse({"ok": True})
    response.delete_cookie(_ADMIN_COOKIE)
    return response


@app.get("/api/admin/documents", dependencies=[Depends(_require_admin)])
def admin_documents():
    """Document management listing: one row per transcription, newest first.

    Combines the transcription history with the on-disk store so archived
    documents (original upload, transcript, both CSVs) remain downloadable
    even after a server restart. Customer fields appear once the
    customer-profile feature records them; they are empty otherwise.
    """
    documents = []
    for entry in reversed(_load_history()):
        tid = str(entry.get("transcription_id", ""))
        store = STORE_DIR / _safe_component(tid)
        meta = _read_metadata(store) if store.is_dir() else {}
        files: dict[str, str] = {}
        if store.is_dir():
            for path in sorted(store.iterdir()):
                if not path.is_file():
                    continue
                name = path.name
                lowered = name.lower()
                if lowered == "transcript.md":
                    files["transcript"] = name
                elif lowered == "metadata.json":
                    continue
                elif lowered.endswith("_items.csv"):
                    files["items"] = name
                elif lowered.endswith("_header.csv"):
                    files["header"] = name
                else:
                    files["original"] = name
        meta_ratings = meta.get("ratings", {})
        customer_name = str(entry.get("customer_name") or meta.get("customer_name", ""))
        # Review flag: stored metadata or baseline reason wins (a document
        # flagged at transcription time stays flagged); a live watch-list
        # match flags existing documents retroactively when the customer is
        # added to review_customers.csv later.
        baseline = regression.read_baseline(store) if store.is_dir() else None
        row_review_reason = (
            str(meta.get("review_reason", ""))
            or str((baseline or {}).get("review_reason", ""))
            or review.match_review_customer(customer_name)
            or ""
        )
        documents.append(
            {
                "transcription_id": tid,
                "file_name": entry.get("file_name") or meta.get("file_name", ""),
                "transcribed_at": entry.get("transcribed_at")
                or meta.get("transcribed_at", ""),
                "page_start": entry.get("page_start"),
                "page_end": entry.get("page_end"),
                "page_count": entry.get("page_count"),
                "customer_name": customer_name,
                "customer_identified": entry.get("customer_identified"),
                "customer_profile": entry.get("customer_profile", ""),
                "needs_review": bool(row_review_reason),
                "review_reason": row_review_reason,
                "ocr_confidence": entry.get("ocr_confidence")
                if entry.get("ocr_confidence") is not None
                else meta.get("ocr_confidence"),
                "confidence_level": entry.get("confidence_level")
                or meta.get("confidence_level", ""),
                "proforma_pages": entry.get("proforma_pages")
                or meta.get("proforma_pages", []),
                "timings": entry.get("timings") or meta.get("timings") or {},
                "ratings": {
                    "items": entry.get("rating_items")
                    or meta_ratings.get("items"),
                    "header": entry.get("rating_header")
                    or meta_ratings.get("header"),
                },
                "files": files,
            }
        )
    return {"documents": documents}


_ORIGINAL_MEDIA_TYPES = {
    ".pdf": "application/pdf",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".gif": "image/gif",
}


@app.get(
    "/api/admin/documents/{transcription_id}/files/{kind}",
    dependencies=[Depends(_require_admin)],
)
def admin_download(transcription_id: str, kind: str):
    """Download an archived document file straight from the store.

    `kind` is one of: original (the uploaded PDF/image), items
    (line-items CSV), header (order-level CSV) or transcript (the
    transcribed markdown). Works for past transcriptions too — the files
    are archived on disk, not held in memory.
    """
    store = STORE_DIR / _safe_component(transcription_id)
    if not store.is_dir():
        raise HTTPException(
            status_code=404,
            detail="No archived files for this transcription.",
        )

    if kind == "transcript":
        path = store / "transcript.md"
        if not path.exists():
            raise HTTPException(status_code=404, detail="Transcript not archived.")
        media_type = "text/markdown; charset=utf-8"
    elif kind in ("items", "header"):
        suffix = "_items.csv" if kind == "items" else "_header.csv"
        candidates = [
            path for path in store.iterdir() if path.name.lower().endswith(suffix)
        ]
        if not candidates:
            raise HTTPException(
                status_code=404, detail=f"{kind} CSV not archived."
            )
        path = candidates[0]
        media_type = "text/csv; charset=utf-8"
    elif kind == "original":
        candidates = [
            path
            for path in store.iterdir()
            if path.is_file()
            and path.name.lower() not in ("transcript.md", "metadata.json")
            and not path.name.lower().endswith(("_items.csv", "_header.csv"))
        ]
        if not candidates:
            raise HTTPException(
                status_code=404, detail="Original upload not archived."
            )
        path = candidates[0]
        media_type = _ORIGINAL_MEDIA_TYPES.get(
            path.suffix.lower(), "application/octet-stream"
        )
    else:
        raise HTTPException(
            status_code=404,
            detail="Unknown file kind. Use original, items, header or transcript.",
        )

    return Response(
        content=path.read_bytes(),
        media_type=media_type,
        headers={"Content-Disposition": f'attachment; filename="{path.name}"'},
    )


@app.post("/api/rate")
async def rate(request: Request):
    """Store the user's 1-5 quality rating for a generated CSV."""
    body = await request.json()
    if not isinstance(body, dict):
        raise HTTPException(status_code=400, detail="Body must be a JSON object.")
    transcription_id = body.get("transcription_id")
    part = body.get("part")
    rating = body.get("rating")
    if not isinstance(transcription_id, str) or not transcription_id:
        raise HTTPException(status_code=400, detail="transcription_id is required.")
    if part not in ("items", "header"):
        raise HTTPException(status_code=400, detail="part must be 'items' or 'header'.")
    if not isinstance(rating, int) or not 1 <= rating <= 5:
        raise HTTPException(status_code=400, detail="rating must be an integer 1-5.")

    ratings_update = {f"rating_{part}": rating}
    entry = _update_history(transcription_id, ratings_update)
    ratings = {"items": (entry or {}).get("rating_items"), "header": (entry or {}).get("rating_header")}
    ratings[part] = rating

    store = STORE_DIR / _safe_component(transcription_id)
    if store.exists():
        metadata = _read_metadata(store)
        metadata.setdefault("ratings", {})
        metadata["ratings"][part] = rating
        _write_metadata(store, metadata)

    return {"ok": True, "transcription_id": transcription_id, "ratings": ratings}


# --- Customer regression guard --------------------------------------------
#
# Per-customer fixes must not disturb customers whose conversion already
# works. Verified conversions are pinned as baselines (with a note); a
# check re-converts every pinned document with the current converter and
# diffs against its baseline, keeping a run history so oscillating
# documents ("fix loops") surface as warnings.


@app.get("/api/admin/regression", dependencies=[Depends(_require_admin)])
def regression_status():
    """Pinned baselines, latest check result per document and loop warnings."""
    runs = regression.load_runs()
    latest_by_id: dict[str, dict] = {}
    for run in runs:
        for result in run.get("results", []):
            tid = str(result.get("transcription_id") or "")
            if tid:
                latest_by_id[tid] = result
    documents = []
    seen = set()

    def document_row(tid: str, file_name: str, customer_name: str, transcribed_at: str) -> dict:
        store = STORE_DIR / _safe_component(tid)
        baseline = regression.read_baseline(store) if store.is_dir() else None
        stored_reason = str((baseline or {}).get("review_reason", ""))
        live_reason = review.match_review_customer(customer_name) or ""
        row_review_reason = stored_reason or live_reason
        return {
            "needs_review": bool(row_review_reason),
            "review_reason": row_review_reason,
            "transcription_id": tid,
            "file_name": file_name or (baseline or {}).get("file_name", ""),
            "customer_name": customer_name or (baseline or {}).get("customer_name", ""),
            "transcribed_at": transcribed_at,
            "baselined": baseline is not None,
            "baseline_created_at": (baseline or {}).get("created_at", ""),
            "baseline_note": (baseline or {}).get("note", ""),
            "last_status": (latest_by_id.get(tid) or {}).get("status", ""),
            "last_run_at": (latest_by_id.get(tid) or {}).get("run_at", "")
            or _latest_run_at(runs, tid),
            "last_changes": (latest_by_id.get(tid) or {}).get("changes", []),
        }

    for entry in reversed(_load_history()):
        tid = str(entry.get("transcription_id", ""))
        if not tid or tid in seen:
            continue
        seen.add(tid)
        documents.append(
            document_row(
                tid,
                str(entry.get("file_name") or ""),
                str(entry.get("customer_name") or ""),
                str(entry.get("transcribed_at") or ""),
            )
        )
    # Archived stores missing from the history file (e.g. history lost or
    # written by an older version) still carry baselines worth reporting.
    if STORE_DIR.is_dir():
        for store in sorted(STORE_DIR.iterdir()):
            if not store.is_dir() or store.name in seen:
                continue
            meta = _read_metadata(store)
            if not meta and not regression.read_baseline(store):
                continue
            documents.append(
                document_row(
                    store.name,
                    str(meta.get("file_name") or ""),
                    str(meta.get("customer_name") or ""),
                    str(meta.get("transcribed_at") or ""),
                )
            )
    return {
        "documents": documents,
        "runs": runs[-10:][::-1],
        "loop_warnings": regression.loop_warnings(runs),
    }


def _latest_run_at(runs: list[dict], tid: str) -> str:
    for run in reversed(runs):
        for result in run.get("results", []):
            if str(result.get("transcription_id") or "") == tid:
                return str(run.get("run_at") or "")
    return ""


@app.post("/api/admin/regression/{transcription_id}/baseline", dependencies=[Depends(_require_admin)])
async def regression_pin(transcription_id: str, request: Request):
    """Pin (or refresh) the baseline for an archived transcription."""
    store = STORE_DIR / _safe_component(transcription_id)
    if not store.is_dir() or not (store / "transcript.md").exists():
        raise HTTPException(
            status_code=404,
            detail="No archived transcript for this transcription.",
        )
    note = ""
    try:
        body = await request.json()
        if isinstance(body, dict):
            note = str(body.get("note") or "")
    except Exception:
        pass
    record = regression.pin_baseline(store, note)
    if record is None:
        raise HTTPException(
            status_code=500, detail="Could not create the baseline."
        )
    logger.info(
        "Regression baseline pinned for %s (%s)", transcription_id, note
    )
    return {
        "ok": True,
        "transcription_id": transcription_id,
        "created_at": record["created_at"],
        "note": record["note"],
    }


@app.delete("/api/admin/regression/{transcription_id}/baseline", dependencies=[Depends(_require_admin)])
def regression_unpin(transcription_id: str):
    store = STORE_DIR / _safe_component(transcription_id)
    if not regression.delete_baseline(store):
        raise HTTPException(status_code=404, detail="No baseline to remove.")
    return {"ok": True, "transcription_id": transcription_id}


@app.post("/api/admin/regression/run", dependencies=[Depends(_require_admin)])
def regression_run():
    """Re-convert every pinned document and diff against its baseline."""
    report = regression.run_check(STORE_DIR)
    logger.info(
        "Regression check: %s unchanged, %s changed, %s errors",
        report["unchanged"], report["changed"], report["errors"],
    )
    return report


app.mount("/", StaticFiles(directory="public", html=True), name="static")


def main() -> None:
    import uvicorn

    uvicorn.run(app, host="127.0.0.1", port=port)


if __name__ == "__main__":
    main()
