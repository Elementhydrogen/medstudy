"""Anti-Interference & Desirable-Difficulty Queue Optimizer for NeuroMem.

Pure Python 3.10+ implementation with zero external dependencies.
"""

from __future__ import annotations

import math
from datetime import datetime, timezone
from typing import Any

# Interference threshold calibrated so confusable twins such as
# "adapt"/"adopt" (~0.363) and "affect"/"effect" (~0.367) are penalized.
INTERFERENCE_THRESHOLD = 0.35
INTERFERENCE_PENALTY_WEIGHT = 2.5
INTERLEAVING_BONUS = 0.15


def _normalize_text(text: str) -> str:
    """Lowercase and strip all non-alphanumeric characters."""
    if not text:
        return ""
    return "".join(ch for ch in text.lower() if ch.isalnum())


def _char_bigrams(text: str) -> set[str]:
    """Return the set of character bigrams for a normalized string."""
    if len(text) < 2:
        return {text} if text else set()
    return {text[i : i + 2] for i in range(len(text) - 1)}


def orthographic_similarity(a: str, b: str) -> float:
    """Compute orthographic similarity in [0.0, 1.0].

    Combines character-bigram Jaccard similarity (0.55 weight) and
    shared prefix ratio (0.45 weight) over normalized strings.
    """
    na = _normalize_text(a)
    nb = _normalize_text(b)

    if not na or not nb:
        return 0.0
    if na == nb:
        return 1.0

    bg_a = _char_bigrams(na)
    bg_b = _char_bigrams(nb)
    union = bg_a | bg_b
    jaccard = (len(bg_a & bg_b) / len(union)) if union else 0.0

    min_len = min(len(na), len(nb))
    max_len = max(len(na), len(nb))
    prefix_len = 0
    for i in range(min_len):
        if na[i] == nb[i]:
            prefix_len += 1
        else:
            break
    prefix_ratio = prefix_len / max_len

    score = 0.55 * jaccard + 0.45 * prefix_ratio
    return min(1.0, max(0.0, score))


def retrievability(
    elapsed_days: float,
    stability: float,
    decay: float = 0.1542,
) -> float:
    """FSRS-6 power-law forgetting curve retrievability in [0.0, 1.0]."""
    if stability <= 0.0:
        return 0.0
    if elapsed_days <= 0.0:
        return 1.0
    factor = 0.9 ** (-1.0 / decay) - 1.0
    r = (1.0 + factor * (elapsed_days / stability)) ** (-decay)
    return min(1.0, max(0.0, r))


def _parse_datetime(value: datetime | str | None) -> datetime | None:
    """Parse a datetime or ISO-8601 string into a UTC-aware datetime."""
    if value is None:
        return None
    if isinstance(value, datetime):
        dt = value
    elif isinstance(value, str):
        raw = value.strip()
        if not raw:
            return None
        if raw.endswith("Z"):
            raw = raw[:-1] + "+00:00"
        dt = datetime.fromisoformat(raw)
    else:
        return None

    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _estimate_retrievability(
    candidate: dict[str, Any],
    now_dt: datetime,
    decay: float,
) -> float:
    """Estimate current retrievability R for a candidate card."""
    stability = float(candidate.get("stability") or 0.0)
    last_reviewed = _parse_datetime(candidate.get("last_reviewed_at"))

    if stability > 0.0 and last_reviewed is not None:
        elapsed_days = max(0.0, (now_dt - last_reviewed).total_seconds() / 86400.0)
        return retrievability(elapsed_days, stability, decay=decay)

    stage = int(candidate.get("stage") or 0)
    if stage > 0:
        # Fallback exponential estimate based on stage and elapsed/due time.
        est_stability_days = 0.5 * (2.0 ** (stage - 1))
        if last_reviewed is not None:
            elapsed_days = max(0.0, (now_dt - last_reviewed).total_seconds() / 86400.0)
            return min(1.0, max(0.0, math.exp(-elapsed_days / est_stability_days)))
        due_at = _parse_datetime(candidate.get("due_at"))
        if due_at is not None:
            overdue_days = (now_dt - due_at).total_seconds() / 86400.0
            if overdue_days >= 0.0:
                return min(1.0, max(0.0, 0.85 * math.exp(-overdue_days / est_stability_days)))
            return 0.92
        return 0.80

    return 0.5


def _desirable_difficulty_score(r: float) -> float:
    """Compute urgency score from retrievability R."""
    if r < 0.72:
        return 1.5 + (0.72 - r)
    if r <= 0.88:
        return 1.2
    if r <= 0.94:
        # Moderate priority tapering down toward over-fresh threshold.
        return 0.4 * (0.94 - r) / 0.06
    return -0.3 - (r - 0.94)


def _score_candidate(
    candidate: dict[str, Any],
    recent_window: list[str],
    now_dt: datetime,
    decay: float,
) -> float:
    """Compute total queue priority score for a single candidate."""
    r = _estimate_retrievability(candidate, now_dt, decay)
    score = _desirable_difficulty_score(r)

    front = str(candidate.get("front") or "")
    if recent_window and front:
        max_sim = max(orthographic_similarity(front, rf) for rf in recent_window)
        if max_sim > INTERFERENCE_THRESHOLD:
            score -= INTERFERENCE_PENALTY_WEIGHT * max_sim

        last_front = recent_window[-1]
        if _normalize_text(front) != _normalize_text(last_front):
            # Interleaving bonus when front/category differs from immediately preceding card.
            score += INTERLEAVING_BONUS

    return score


def rank_study_candidates(
    candidates: list[dict[str, Any]],
    recent_fronts: list[str],
    now: datetime | None = None,
    decay: float = 0.1542,
) -> list[dict[str, Any]]:
    """Rank study candidates by desirable difficulty, anti-interference, and interleaving."""
    now_dt = _parse_datetime(now) or datetime.now(timezone.utc)
    recent_window = recent_fronts[-5:] if recent_fronts else []

    scored = [
        (_score_candidate(cand, recent_window, now_dt, decay), idx, cand)
        for idx, cand in enumerate(candidates)
    ]
    scored.sort(key=lambda item: (-item[0], item[1]))
    return [item[2] for item in scored]
