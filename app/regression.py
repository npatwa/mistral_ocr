"""Per-customer regression guard.

Fixes are increasingly customer-specific (Seddiq pack sizes, Mubarak
layout re-anchoring, Jahra balances, ...), so a change aimed at one
customer can silently disturb another customer's conversion. This module
keeps a record of that:

- Every archived transcription can be "pinned" as a baseline: the CSVs
  the current converter produces for its archived transcript are stored
  alongside the document, together with a free-text note (e.g.
  "verified after the pack-size fix, PR #64"). The set of pinned
  documents IS the record of customers whose output we depend on.
- "Running the check" re-converts every pinned document with the
  current code and diffs the result against its baseline, producing a
  per-document report (unchanged / changed / error).
- Every run is appended to a on-disk run history. When the same
  document keeps flipping to "changed" on consecutive runs, that is
  reported as a possible fix loop, so oscillating customer-specific
  repairs are visible instead of hiding in a long history.

The check re-runs the converter on the *archived transcript* rather
than the in-memory transcription, so it works after server restarts and
needs no API access. Both the baseline and the check go through the
same reconstruction path, which keeps the comparison apples-to-apples
(translation-pass wording and OCR runs are intentionally excluded —
this guards converter behavior, not model drift).
"""

from __future__ import annotations

import csv
import io
import json
import logging
import re
from datetime import datetime, timezone
from pathlib import Path

from .csv_convert import transcription_to_csv, transcription_to_header_csv
from .models import DocumentAnnotation, Transcription, TranscriptionPage

logger = logging.getLogger("uvicorn.error")

# Run history lives next to transcription_history.json (cwd-relative,
# like every other app-side state file).
RUNS_FILE = Path("regression_runs.json")
# How many runs to keep on disk (and how far back loop detection looks).
MAX_RUNS_KEPT = 50
# A document whose output changed on this many *consecutive* checks is
# reported as a possible fix loop.
LOOP_THRESHOLD = 3
# Cap on per-document change entries returned per run.
MAX_DIFF_ENTRIES = 8

_PAGE_SPLIT_RE = re.compile(r"^--- Page (\d+) ---$", re.MULTILINE)


# --- Transcription reconstruction from the archive ------------------------


def reconstruct_transcription(store: Path, meta: dict) -> Transcription | None:
    """Rebuild a Transcription from an archived store directory.

    Uses transcript.md for the page markdown and metadata.json for the
    customer annotation and (when archived) the PDF text layer. The
    result is good enough to re-run the CSV converter; it deliberately
    carries no translations so the output depends only on the converter
    code, not on the translation model.
    """
    transcript_path = store / "transcript.md"
    if not transcript_path.exists():
        return None
    try:
        transcript = transcript_path.read_text(encoding="utf-8")
    except OSError as error:
        logger.warning("Could not read %s: %s", transcript_path, error)
        return None

    markers = _PAGE_SPLIT_RE.findall(transcript)
    # re.split with a capture group yields [pre, group, section, ...]: the
    # sections sit at the even positions after the first element.
    sections = _PAGE_SPLIT_RE.split(transcript)[2::2]
    if not sections:
        return None
    # Page labels in the CSV are page.index + 1 (relative), so rebuild
    # pages sequentially regardless of the absolute numbers in the
    # markers (which reflect page-range slicing in the live run).
    pages = [
        TranscriptionPage(index=position, markdown=section)
        for position, section in enumerate(sections)
    ]

    annotation = _rebuild_annotation(meta)
    text_layer = meta.get("text_layer") if isinstance(meta.get("text_layer"), list) else None
    return Transcription(
        id=str(meta.get("transcription_id") or store.name),
        file_name=str(meta.get("file_name") or store.name),
        page_count=len(pages),
        pages=pages,
        annotation=annotation,
        translations=None,
        created_at=str(meta.get("transcribed_at") or ""),
        text_layer=text_layer,
    )


def _rebuild_annotation(meta: dict) -> DocumentAnnotation | None:
    """Rebuild the annotation from metadata.

    Newer archives carry the full annotation dict; older ones only the
    customer name, which is the single field the converter consumes
    (customer-profile activation). Returns None when no customer is
    known so unidentified documents convert under the default layout.
    """
    stored = meta.get("annotation")
    if isinstance(stored, dict) and stored.get("customer_name"):
        try:
            return DocumentAnnotation(**stored)
        except Exception as error:  # noqa: BLE001 - fall back below
            logger.warning("Stored annotation unusable for %s: %s", meta.get("transcription_id"), error)
    customer = str(meta.get("customer_name") or "")
    if not customer:
        return None
    return DocumentAnnotation(
        document_type="", language="", title="", summary="",
        order_number="", customer_name=customer, branch="",
        order_date="", delivery_date="", discount_free_instructions="",
    )


def convert_reconstructed(transcription: Transcription) -> tuple[str, str, list[str]]:
    """Run both converters over a reconstructed transcription."""
    warnings: list[str] = []
    items_csv = transcription_to_csv(transcription, warnings)
    header_csv = transcription_to_header_csv(transcription)
    return items_csv, header_csv, warnings


# --- Baselines ------------------------------------------------------------


def baseline_path(store: Path) -> Path:
    # Kept in its own subdirectory so the admin file listing (which scans
    # store files) is unaffected.
    return store / "regression" / "baseline.json"


def read_baseline(store: Path) -> dict | None:
    path = baseline_path(store)
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def pin_baseline(store: Path, note: str = "") -> dict | None:
    """Pin the current converter output for an archived document.

    Returns the stored baseline record, or None when the document has
    no archived transcript to convert.
    """
    meta = _read_store_metadata(store)
    transcription = reconstruct_transcription(store, meta)
    if transcription is None:
        return None
    items_csv, header_csv, _ = convert_reconstructed(transcription)
    record = {
        "created_at": _now(),
        "note": (note or "").strip(),
        "customer_name": str(meta.get("customer_name") or ""),
        "file_name": str(meta.get("file_name") or ""),
        "page_count": transcription.page_count,
        "items_csv": items_csv,
        "header_csv": header_csv,
    }
    path = baseline_path(store)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8"
        )
    except OSError as error:
        logger.warning("Could not save regression baseline: %s", error)
        return None
    return record


def delete_baseline(store: Path) -> bool:
    path = baseline_path(store)
    try:
        path.unlink(missing_ok=True)
        return True
    except OSError as error:
        logger.warning("Could not delete regression baseline: %s", error)
        return False


def _read_store_metadata(store: Path) -> dict:
    path = store / "metadata.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


# --- Diffing --------------------------------------------------------------


def diff_csvs(old_text: str, new_text: str, max_entries: int = MAX_DIFF_ENTRIES) -> list[str]:
    """Human-readable field-level differences between two items CSVs.

    Rows are keyed by (page, line) — the converter's stable row address —
    so inserted/dropped rows do not cascade into unrelated complaints.
    """
    old_rows = _csv_rows(old_text)
    new_rows = _csv_rows(new_text)
    changes: list[str] = []
    if len(old_rows) != len(new_rows):
        changes.append(f"row count changed: {len(old_rows)} → {len(new_rows)}")
    for key in sorted(set(old_rows) | set(new_rows), key=_row_sort_key):
        old_row = old_rows.get(key, {})
        new_row = new_rows.get(key, {})
        if not old_row:
            if len(changes) < max_entries:
                changes.append(f"row {key[0]}/{key[1]}: added")
            continue
        if not new_row:
            if len(changes) < max_entries:
                changes.append(f"row {key[0]}/{key[1]}: removed")
            continue
        for column in old_row:
            old_value = (old_row.get(column) or "").strip()
            new_value = (new_row.get(column) or "").strip()
            if old_value != new_value and len(changes) < max_entries:
                changes.append(
                    f"row {key[0]}/{key[1]}: {column} "
                    f"'{old_value[:40]}' → '{new_value[:40]}'"
                )
    if len(changes) >= max_entries:
        changes.append("… more changes not shown")
    return changes


def _csv_rows(text: str) -> dict[tuple[str, str], dict[str, str]]:
    rows: dict[tuple[str, str], dict[str, str]] = {}
    for position, row in enumerate(
        csv.DictReader(io.StringIO(text or ""))
    ):
        key = ((row.get("page") or "").strip(), (row.get("line") or str(position)).strip())
        rows.setdefault(key, row)
    return rows


def _row_sort_key(key: tuple[str, str]):
    def numeric(value: str) -> tuple[int, object]:
        return (0, int(value)) if value.isdigit() else (1, value)

    return (numeric(key[0]), numeric(key[1]))


# --- Run history + loop detection -----------------------------------------


def load_runs() -> list[dict]:
    try:
        data = json.loads(RUNS_FILE.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except (OSError, ValueError):
        return []


def append_run(entry: dict) -> None:
    runs = load_runs()
    runs.append(entry)
    try:
        RUNS_FILE.write_text(
            json.dumps(runs[-MAX_RUNS_KEPT:], ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
    except OSError as error:
        logger.warning("Could not save regression run history: %s", error)


def loop_warnings(runs: list[dict] | None = None) -> list[dict]:
    """Documents whose output changed on LOOP_THRESHOLD consecutive checks."""
    runs = runs if runs is not None else load_runs()
    streaks: dict[str, int] = {}
    warnings: list[dict] = []
    for run in runs:
        for result in run.get("results", []):
            tid = str(result.get("transcription_id") or "")
            if not tid:
                continue
            streaks[tid] = (
                streaks.get(tid, 0) + 1
                if result.get("status") == "changed"
                else 0
            )
    for tid, streak in streaks.items():
        if streak >= LOOP_THRESHOLD:
            latest = _latest_result(runs, tid)
            warnings.append(
                {
                    "transcription_id": tid,
                    "file_name": (latest or {}).get("file_name", ""),
                    "customer_name": (latest or {}).get("customer_name", ""),
                    "consecutive_changes": streak,
                    "message": (
                        f"output changed on the last {streak} regression checks — "
                        "possible fix loop between customer adjustments"
                    ),
                }
            )
    return warnings


def _latest_result(runs: list[dict], tid: str) -> dict | None:
    for run in reversed(runs):
        for result in run.get("results", []):
            if str(result.get("transcription_id") or "") == tid:
                return result
    return None


# --- The check ------------------------------------------------------------


def run_check(store_root: Path) -> dict:
    """Re-convert every pinned document and diff against its baseline."""
    results: list[dict] = []
    for store in sorted(path for path in store_root.iterdir() if path.is_dir()):
        baseline = read_baseline(store)
        if baseline is None:
            continue
        meta = _read_store_metadata(store)
        entry = {
            "transcription_id": store.name,
            "file_name": str(meta.get("file_name") or baseline.get("file_name") or store.name),
            "customer_name": str(meta.get("customer_name") or baseline.get("customer_name") or ""),
        }
        transcription = reconstruct_transcription(store, meta)
        if transcription is None:
            entry.update(status="error", changes=["transcript.md missing from the archive"])
            results.append(entry)
            continue
        try:
            items_csv, header_csv, _ = convert_reconstructed(transcription)
        except Exception as error:  # noqa: BLE001 - report, never abort the run
            logger.exception("Regression conversion failed for %s", store.name)
            entry.update(status="error", changes=[f"conversion failed: {error}"])
            results.append(entry)
            continue
        changes = diff_csvs(baseline.get("items_csv", ""), items_csv)
        if (baseline.get("header_csv") or "") != header_csv:
            changes.append("header CSV changed")
        entry.update(status="changed" if changes else "unchanged", changes=changes)
        results.append(entry)

    report = {"run_at": _now(), "results": results}
    append_run(report)
    report["loop_warnings"] = loop_warnings()
    report["unchanged"] = sum(1 for r in results if r["status"] == "unchanged")
    report["changed"] = sum(1 for r in results if r["status"] == "changed")
    report["errors"] = sum(1 for r in results if r["status"] == "error")
    return report


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
