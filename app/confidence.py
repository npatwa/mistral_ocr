"""OCR confidence-score extraction and aggregation.

Mistral's Document AI (OCR 4.x generation) can return per-page confidence
scores when the request sets ``confidence_scores_granularity`` (see
``app/transcribe.py``). Each response page carries::

    confidence_scores:
        average_page_confidence_score: float   # mean over the page's tokens
        minimum_page_confidence_score: float   # weakest token on the page

Everything in this module is defensive: any missing field, null value,
unexpected shape, or legacy model that simply does not return scores must
degrade to ``None`` so the rest of the app behaves exactly as it did before
confidence existed (no chip in the UI, no warning - never a crash).
"""

from __future__ import annotations

import logging
import os

logger = logging.getLogger("mistral-doc-app")

# UI thresholds. A transcription whose aggregated confidence is at or above
# _DEFAULT_GOOD is shown as high confidence; below _DEFAULT_FLOOR it is
# flagged as low confidence; in between it is shown as medium. Both are
# env-tunable (MISTRAL_OCR_CONFIDENCE_GOOD / MISTRAL_OCR_CONFIDENCE_FLOOR)
# and should be recalibrated once real documents with known ground truth
# have been collected (see README "OCR confidence scores").
_DEFAULT_GOOD = 0.9
_DEFAULT_FLOOR = 0.75


def _env_threshold(name: str, default: float) -> float:
    raw = (os.environ.get(name, "") or "").strip()
    if not raw:
        return default
    try:
        value = float(raw)
    except ValueError:
        logger.warning("Invalid %s=%r - using default %.2f", name, raw, default)
        return default
    return min(1.0, max(0.0, value))


def good_threshold() -> float:
    """Confidence at/above which output is considered high-confidence."""
    return _env_threshold("MISTRAL_OCR_CONFIDENCE_GOOD", _DEFAULT_GOOD)


def floor_threshold() -> float:
    """Confidence below which output is flagged as low-confidence."""
    return _env_threshold("MISTRAL_OCR_CONFIDENCE_FLOOR", _DEFAULT_FLOOR)


def _as_score(value: object) -> float | None:
    """Coerce a raw API value to a sane 0..1 float, else None."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    score = float(value)
    if score < 0.0 or score > 1.0 or score != score:  # NaN guard
        return None
    return score


def _field(container: object, name: str) -> object:
    """Read ``container.name`` for objects and dicts alike; None if absent."""
    if isinstance(container, dict):
        return container.get(name)
    return getattr(container, name, None)


def extract_page_confidence(page: object) -> float | None:
    """Average confidence score for one OCR response page, or None.

    Tolerates every documented failure mode: ``confidence_scores`` absent
    (granularity not requested / disabled), null (model without confidence
    support), a non-scoring field value, and score objects or plain dicts.
    """
    if page is None:
        return None
    scores = _field(page, "confidence_scores")
    if scores is None:
        return None
    raw = _field(scores, "average_page_confidence_score")
    if raw is None:
        # Shape drift fallback: any single numeric field is better than
        # nothing, but only accept the documented minimum as a last resort.
        raw = _field(scores, "minimum_page_confidence_score")
    return _as_score(raw)


def extract_page_minimum(page: object) -> float | None:
    """Minimum (weakest-token) confidence score for one page, or None."""
    if page is None:
        return None
    scores = _field(page, "confidence_scores")
    if scores is None:
        return None
    return _as_score(_field(scores, "minimum_page_confidence_score"))


def aggregate_confidences(
    entries: list[tuple[float | None, int] | None],
) -> float | None:
    """Document-level confidence from per-page ``(score, weight)`` entries.

    The document score is a length-weighted mean of the page scores: a
    dense page with lots of table text carries proportionally more weight
    than a near-empty cover sheet. The weakest page then floors the
    aggregate - a good average must not hide one catastrophically mis-read
    page, which is exactly the failure mode this feature exists to surface.

    Returns None when no page carried a score (confidence disabled or
    unsupported), so callers can treat the feature as entirely absent.
    """
    scored = []
    for entry in entries:
        if not entry:
            continue
        score, weight = entry
        if score is not None:
            scored.append((score, weight))
    if not scored:
        return None
    total_weight = sum(weight for _, weight in scored)
    if total_weight <= 0:
        mean = sum(score for score, _ in scored) / len(scored)
    else:
        mean = sum(score * weight for score, weight in scored) / total_weight
    weakest = min(score for score, _ in scored)
    return round(min(mean, weakest), 4)


def confidence_level(score: float | None) -> str:
    """Bucket a confidence score: "high", "medium", "low", or "" (unknown).

    An empty string means "no confidence available" - the UI hides the
    chip instead of guessing.
    """
    if score is None:
        return ""
    if score >= good_threshold():
        return "high"
    if score >= floor_threshold():
        return "medium"
    return "low"
