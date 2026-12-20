"""NeuroMem v1: 6-pillar FSRS-6 spaced repetition scheduler.

Zero external dependencies (Python 3.10+ standard library only).

Pillars:
1. Exact FSRS-6 21-parameter DSR (Difficulty, Stability, Retrievability) core.
2. ARTS / ACT-R response-time fluency modulation.
3. Sleep-dependent consolidation boundary bonus (UTC+8 calendar day crossing).
4. Exam-deadline horizon compression (SSP-MMC inspired).
5. Intra-session cognitive fatigue compensation.
6. Online per-user decay optimizer via 1D grid search over log-loss.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import math
from typing import Any, Mapping, Optional, Sequence

__all__ = [
    "FSRS6_DEFAULT_WEIGHTS",
    "retrievability",
    "schedule_neuromem",
    "preview_neuromem",
    "estimate_retention_neuromem",
    "optimize_user_decay",
    "stage_from_stability",
    "stage_label",
    "format_minutes_label",
]

TZ_UTC8 = timezone(timedelta(hours=8))

FSRS6_DEFAULT_WEIGHTS: list[float] = [
    0.212,
    1.2931,
    2.3065,
    8.2956,
    6.4133,
    0.8334,
    3.0194,
    0.001,
    1.8722,
    0.1666,
    0.796,
    1.4835,
    0.0614,
    0.2629,
    1.6483,
    0.6014,
    1.8729,
    0.5425,
    0.0912,
    0.0658,
    0.1542,
]

_STAGE_LABELS: tuple[str, ...] = (
    "未学",  # 0
    "初识",  # 1
    "巩固",  # 2
    "熟悉",  # 3
    "记忆",  # 4
    "强化",  # 5
    "稳定",  # 6
    "牢记",  # 7
    "精通",  # 8
    "长期",  # 9
    "永久",  # 10
)

_STAGE_THRESHOLDS_DAYS: tuple[float, ...] = (
    0.5,
    1.0,
    2.0,
    4.0,
    7.0,
    15.0,
    30.0,
    60.0,
    120.0,
)

_RELEARN_MINUTES_ON_LAPSE = 10


def _clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


def _parse_datetime(value: datetime | str | None, default_tz: timezone = TZ_UTC8) -> Optional[datetime]:
    if value is None:
        return None
    if isinstance(value, datetime):
        dt = value
    elif isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        dt = datetime.fromisoformat(text)
    else:
        raise TypeError(f"Unsupported datetime value: {type(value)!r}")

    if dt.tzinfo is None:
        return dt.replace(tzinfo=default_tz)
    return dt


def _to_utc8(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=TZ_UTC8)
    return dt.astimezone(TZ_UTC8)


def _decay_factor(decay: float) -> float:
    d = max(1e-6, float(decay))
    return 0.9 ** (-1.0 / d) - 1.0


def retrievability(elapsed_days: float, stability: float, decay: float = 0.1542) -> float:
    """Compute FSRS-6 power-law forgetting-curve retrievability in [0.0, 1.0]."""
    if elapsed_days <= 0.0:
        return 1.0
    if stability <= 0.0:
        return 0.0
    d = max(1e-6, float(decay))
    factor = _decay_factor(d)
    r = (1.0 + factor * float(elapsed_days) / float(stability)) ** (-d)
    return _clamp(r, 0.0, 1.0)


def _initial_stability(grade: int, w: Sequence[float]) -> float:
    return max(0.1, float(w[grade - 1]))


def _initial_difficulty(grade: int, w: Sequence[float]) -> float:
    d0 = float(w[4]) - math.exp(float(w[5]) * (grade - 1)) + 1.0
    return _clamp(d0, 1.0, 10.0)


def _next_difficulty(
    difficulty: float,
    grade: int,
    w: Sequence[float],
    session_step: int = 1,
    difficulty_bias: float = 0.0,
) -> float:
    """FSRS-6 difficulty update with mean reversion and fatigue compensation."""
    d0_4 = _clamp(_initial_difficulty(4, w) + difficulty_bias, 1.0, 10.0)
    delta_d = -float(w[6]) * (grade - 3) * (10.0 - difficulty) / 9.0
    if session_step > 35 and grade == 1:
        delta_d *= 0.5
    d_reverted = float(w[7]) * d0_4 + (1.0 - float(w[7])) * (difficulty + delta_d)
    return _clamp(d_reverted, 1.0, 10.0)


def _get_subject_defaults(subject: str) -> dict[str, Any]:
    try:
        from neuro_personalizer import get_subject_profile
        return get_subject_profile(subject)
    except ImportError:
        return {
            "rt_baseline_ms": 2400.0,
            "target_retention": 0.90,
            "sleep_weight": 1.0,
            "deadline_weight": 1.0,
        }


def _extract_profile_params(
    user_profile: Optional[Mapping[str, Any]],
) -> tuple[Optional[float], float, float, Optional[float]]:
    """Extract (w_decay, stability_scale, difficulty_bias, rt_median_ms) safely."""
    if not user_profile:
        return None, 1.0, 0.0, None

    p_decay: Optional[float] = None
    raw_decay = user_profile.get("w_decay")
    if isinstance(raw_decay, (int, float)) and 0.01 <= float(raw_decay) <= 1.0:
        p_decay = float(raw_decay)

    s_scale = 1.0
    raw_scale = user_profile.get("stability_scale")
    if isinstance(raw_scale, (int, float)) and 0.2 <= float(raw_scale) <= 3.0:
        s_scale = float(raw_scale)

    d_bias = 0.0
    raw_bias = user_profile.get("difficulty_bias")
    if isinstance(raw_bias, (int, float)) and -3.0 <= float(raw_bias) <= 3.0:
        d_bias = float(raw_bias)

    p_rt: Optional[float] = None
    raw_rt = user_profile.get("rt_median_ms")
    if isinstance(raw_rt, (int, float)) and float(raw_rt) > 0.0:
        p_rt = float(raw_rt)

    return p_decay, s_scale, d_bias, p_rt


def _same_day_stability(stability: float, grade: int, w: Sequence[float]) -> float:
    s_next = stability * math.exp(float(w[17]) * (grade - 3 + float(w[18]))) * (stability ** (-float(w[19])))
    if grade >= 3:
        s_next = max(s_next, stability)
    return max(0.1, s_next)


def _interday_recall_stability(
    stability: float,
    difficulty: float,
    r: float,
    grade: int,
    w: Sequence[float],
) -> float:
    hard_good_easy = float(w[15]) if grade == 2 else (float(w[16]) if grade == 4 else 1.0)
    s_inc = (
        1.0
        + math.exp(float(w[8]))
        * (11.0 - difficulty)
        * (stability ** (-float(w[9])))
        * (math.exp(float(w[10]) * (1.0 - r)) - 1.0)
        * hard_good_easy
    )
    return max(0.1, stability * s_inc)


def _post_lapse_stability(
    stability: float,
    difficulty: float,
    r: float,
    w: Sequence[float],
) -> float:
    s_f = (
        float(w[11])
        * (difficulty ** (-float(w[12])))
        * (((stability + 1.0) ** float(w[13])) - 1.0)
        * math.exp(float(w[14]) * (1.0 - r))
    )
    if stability > 0.1:
        return _clamp(s_f, 0.1, stability * 0.9999)
    return 0.1


def stage_from_stability(stability: float) -> int:
    """Map stability (in days) to discrete mastery stage 0..10."""
    if stability <= 0.0:
        return 0
    for idx, threshold in enumerate(_STAGE_THRESHOLDS_DAYS, start=1):
        if stability < threshold:
            return idx
    return 10


def stage_label(stage: int) -> str:
    """Return human-readable Chinese label for mastery stage 0..10."""
    idx = max(0, min(len(_STAGE_LABELS) - 1, int(stage)))
    return _STAGE_LABELS[idx]


def format_minutes_label(minutes: int | float) -> str:
    """Format an interval in minutes into a concise Chinese duration string."""
    mins = max(1, int(round(minutes)))
    if mins < 60:
        return f"{mins}分钟"
    if mins < 1440:
        hours = max(1, int(round(mins / 60.0)))
        return f"{hours}小时"
    if mins < 43200:
        days = max(1, int(round(mins / 1440.0)))
        return f"{days}天"
    if mins < 525600:
        months = max(1, int(round(mins / 43200.0)))
        return f"{months}个月"
    years = round(mins / 525600.0, 1)
    if years.is_integer():
        return f"{int(years)}年"
    return f"{years}年"


def _apply_rt_modulation(
    grade: int,
    s_base: float,
    s_next: float,
    d_next: float,
    response_time_ms: Optional[float],
    user_median_rt_ms: float,
    session_step: int,
) -> tuple[float, float, str]:
    """Apply Pillar 2 ARTS/ACT-R response-time fluency modulation."""
    if grade == 1:
        return s_next, d_next, "重学巩固"

    if response_time_ms is None:
        return s_next, d_next, "正常提取"

    rt = _clamp(float(response_time_ms), 300.0, 30000.0)
    median_rt = max(300.0, float(user_median_rt_ms))
    rt_ratio = rt / median_rt

    if grade >= 3 and rt_ratio < 0.70:
        boost_frac = 0.18 * _clamp((0.70 - rt_ratio) / 0.70, 0.0, 1.0)
        gain = max(0.0, s_next - s_base)
        s_mod = s_base + gain * (1.0 + boost_frac)
        d_mod = _clamp(d_next - 0.25, 1.0, 10.0)
        return max(0.1, s_mod), d_mod, "秒杀流畅"

    hesitation_threshold = 2.20 if session_step > 35 else 1.80
    if grade == 3 and rt_ratio > hesitation_threshold:
        gain = max(0.0, s_next - s_base)
        s_mod = s_base + gain * (1.0 - 0.22)
        d_mod = _clamp(d_next + 0.35, 1.0, 10.0)
        return max(0.1, s_mod), d_mod, "犹豫脆弱"

    return s_next, d_next, "正常提取"


def schedule_neuromem(
    card_state: Optional[Mapping[str, Any]] = None,
    rating: int = 3,
    *,
    now: datetime | str | None = None,
    response_time_ms: Optional[float] = None,
    user_median_rt_ms: Optional[float] = None,
    session_step: int = 1,
    exam_date: datetime | str | None = None,
    target_retention: Optional[float] = None,
    decay: Optional[float] = None,
    weights: Optional[Sequence[float]] = None,
    user_profile: Optional[Mapping[str, Any]] = None,
    subject: str = "vocab",
) -> dict[str, Any]:
    """Schedule the next review using the 6-pillar NeuroMem v1 engine.

    Args:
        card_state: Existing card state dict (or None for a new card).
            Expected optional keys: ``stability``, ``difficulty``, ``reps``,
            ``lapses``, ``last_reviewed_at``.
        rating: Review grade in ``{1, 2, 3, 4}`` (Again, Hard, Good, Easy).
        now: Current timestamp (datetime or ISO string). Defaults to current UTC+8 time.
        response_time_ms: Response latency in milliseconds (clamped to [300, 30000]).
        user_median_rt_ms: Baseline user median response time in ms.
        session_step: 1-based index of the card within the current study session.
        exam_date: Optional target exam deadline (datetime or ISO date/datetime string).
        target_retention: Desired retention probability in (0, 1).
        decay: Optional personalized forgetting-curve decay (defaults to ``w[20]``).
        weights: Optional 21-element FSRS-6 parameter vector.
        user_profile: Optional calibrated brain profile from ``calibrate_user_brain``.
        subject: Subject identifier (``vocab``, ``anatomy``, ``physiology``, ``politics``).

    Returns:
        Updated scheduling state dictionary.
    """
    grade = int(rating)
    if grade not in (1, 2, 3, 4):
        raise ValueError(f"rating must be 1, 2, 3, or 4; got {rating!r}")

    w = list(weights) if weights is not None else list(FSRS6_DEFAULT_WEIGHTS)
    if len(w) != 21:
        raise ValueError(f"weights must have length 21; got {len(w)}")

    subject_prof = _get_subject_defaults(subject)
    prof_decay, stability_scale, difficulty_bias, prof_rt = _extract_profile_params(user_profile)

    if decay is not None:
        active_decay = max(1e-6, float(decay))
    elif prof_decay is not None:
        active_decay = max(1e-6, prof_decay)
    else:
        active_decay = float(w[20])

    if target_retention is not None:
        req_retention = _clamp(float(target_retention), 0.50, 0.99)
    else:
        req_retention = _clamp(float(subject_prof.get("target_retention", 0.90)), 0.50, 0.99)

    if user_median_rt_ms is not None:
        active_median_rt = float(user_median_rt_ms)
    elif prof_rt is not None:
        active_median_rt = prof_rt
    elif subject != "vocab":
        active_median_rt = float(subject_prof.get("rt_baseline_ms", 2800.0))
    else:
        active_median_rt = 2800.0

    sleep_weight = float(subject_prof.get("sleep_weight", 1.0))
    deadline_weight = float(subject_prof.get("deadline_weight", 1.0))

    now_dt = _parse_datetime(now) if now is not None else datetime.now(TZ_UTC8)
    assert now_dt is not None
    now_local = _to_utc8(now_dt)

    state = card_state or {}
    prev_reps = int(state.get("reps") or 0)
    prev_lapses = int(state.get("lapses") or 0)
    prev_stability = float(state.get("stability") or 0.0)
    prev_difficulty = float(state.get("difficulty") or 0.0)
    last_reviewed_dt = _parse_datetime(state.get("last_reviewed_at"))

    is_new = prev_reps == 0 or prev_stability <= 0.0 or last_reviewed_dt is None

    if is_new:
        elapsed_days = 0.0
        r_before = 1.0
        s_base = 0.0
        s_next = _initial_stability(grade, w)
        d_next = _clamp(_initial_difficulty(grade, w) + difficulty_bias, 1.0, 10.0)
        crossed_sleep = False
    else:
        assert last_reviewed_dt is not None
        last_local = _to_utc8(last_reviewed_dt)
        elapsed_days = max(0.0, (now_local - last_local).total_seconds() / 86400.0)
        r_before = retrievability(elapsed_days, prev_stability * stability_scale, active_decay)
        s_base = prev_stability
        crossed_sleep = last_local.date() < now_local.date()
        is_same_day = elapsed_days < 1.0 and not crossed_sleep

        base_d = prev_difficulty or _clamp(_initial_difficulty(3, w) + difficulty_bias, 1.0, 10.0)
        d_next = _next_difficulty(
            base_d,
            grade,
            w,
            session_step=session_step,
            difficulty_bias=difficulty_bias,
        )
        if is_same_day:
            s_next = _same_day_stability(prev_stability, grade, w)
        elif grade >= 2:
            s_next = _interday_recall_stability(prev_stability, base_d, r_before, grade, w)
        else:
            s_next = _post_lapse_stability(prev_stability, base_d, r_before, w)

    # Pillar 2: ARTS / ACT-R Response-Time Fluency Modulation
    s_next, d_next, fluency_tag = _apply_rt_modulation(
        grade=grade,
        s_base=s_base,
        s_next=s_next,
        d_next=d_next,
        response_time_ms=response_time_ms,
        user_median_rt_ms=active_median_rt,
        session_step=session_step,
    )

    # Pillar 3: Sleep-Dependent Consolidation Boundary Bonus
    sleep_bonus_applied = False
    if not is_new and grade >= 3 and crossed_sleep and 0.1 < prev_stability < 7.0:
        s_next *= 1.0 + 0.10 * sleep_weight
        sleep_bonus_applied = True

    # Pillar 4: Exam-Deadline Horizon Compression
    factor = _decay_factor(active_decay)
    effective_s = s_next * stability_scale
    optimal_days = (effective_s / factor) * (req_retention ** (-1.0 / active_decay) - 1.0)
    optimal_days = max(1.0 / 1440.0, optimal_days)

    deadline_compressed = False
    exam_dt = _parse_datetime(exam_date, default_tz=TZ_UTC8)
    if grade >= 2 and exam_dt is not None:
        exam_local = _to_utc8(exam_dt)
        if now_local < exam_local:
            days_to_exam = (exam_local - now_local).total_seconds() / 86400.0
            if now_local + timedelta(days=optimal_days) > exam_local:
                compress_ratio = _clamp(0.75 / max(0.5, deadline_weight), 0.50, 0.85)
                compressed = min(optimal_days, compress_ratio * days_to_exam)
                if days_to_exam > 0.5:
                    compressed = max(0.5, compressed)
                optimal_days = min(days_to_exam, compressed)
                deadline_compressed = True

    if grade == 1:
        requeue = True
        interval_minutes = _RELEARN_MINUTES_ON_LAPSE
        interval_days = round(interval_minutes / 1440.0, 4)
    else:
        requeue = False
        interval_minutes = max(1, int(round(optimal_days * 1440.0)))
        interval_days = round(interval_minutes / 1440.0, 4)

    due_dt = now_local + timedelta(minutes=interval_minutes)
    stage = stage_from_stability(s_next)

    return {
        "stage": stage,
        "stage_label": stage_label(stage),
        "interval_minutes": interval_minutes,
        "interval_days": interval_days,
        "interval_label": format_minutes_label(interval_minutes),
        "due_at": due_dt.isoformat(),
        "last_reviewed_at": now_local.isoformat(),
        "lapses": prev_lapses + (1 if grade == 1 else 0),
        "reps": prev_reps + 1,
        "stability": round(s_next, 4),
        "difficulty": round(d_next, 4),
        "retrievability_pct": round(r_before * 100.0, 1),
        "retrievability_before": round(r_before, 6),
        "fluency_tag": fluency_tag,
        "sleep_bonus_applied": sleep_bonus_applied,
        "deadline_compressed": deadline_compressed,
        "requeue": requeue,
    }


def preview_neuromem(
    card_state: Optional[Mapping[str, Any]] = None,
    *,
    now: datetime | str | None = None,
    user_median_rt_ms: Optional[float] = None,
    session_step: int = 1,
    exam_date: datetime | str | None = None,
    target_retention: Optional[float] = None,
    decay: Optional[float] = None,
    weights: Optional[Sequence[float]] = None,
    user_profile: Optional[Mapping[str, Any]] = None,
    subject: str = "vocab",
) -> dict[int, dict[str, Any]]:
    """Preview scheduling outcomes for all four ratings (1=Again, 2=Hard, 3=Good, 4=Easy)."""
    now_dt = _parse_datetime(now) if now is not None else datetime.now(TZ_UTC8)
    return {
        g: schedule_neuromem(
            card_state=card_state,
            rating=g,
            now=now_dt,
            response_time_ms=None,
            user_median_rt_ms=user_median_rt_ms,
            session_step=session_step,
            exam_date=exam_date,
            target_retention=target_retention,
            decay=decay,
            weights=weights,
            user_profile=user_profile,
            subject=subject,
        )
        for g in (1, 2, 3, 4)
    }


def estimate_retention_neuromem(
    card_state: Mapping[str, Any],
    *,
    now: datetime | str | None = None,
    decay: Optional[float] = None,
    user_profile: Optional[Mapping[str, Any]] = None,
    subject: str = "vocab",
) -> float:
    """Estimate current recall probability [0.0, 1.0] for a card at ``now``."""
    stability = float(card_state.get("stability") or 0.0)
    last_reviewed_dt = _parse_datetime(card_state.get("last_reviewed_at"))
    if stability <= 0.0 or last_reviewed_dt is None:
        return 0.0
    _ = subject
    prof_decay, stability_scale, _, _ = _extract_profile_params(user_profile)
    if decay is not None:
        active_decay = max(1e-6, float(decay))
    elif prof_decay is not None:
        active_decay = max(1e-6, prof_decay)
    else:
        active_decay = 0.1542
    now_dt = _parse_datetime(now) if now is not None else datetime.now(TZ_UTC8)
    assert now_dt is not None
    elapsed_days = max(0.0, (_to_utc8(now_dt) - _to_utc8(last_reviewed_dt)).total_seconds() / 86400.0)
    return retrievability(elapsed_days, stability * stability_scale, active_decay)


def optimize_user_decay(review_history: Sequence[Mapping[str, Any]]) -> float:
    """Online 1D grid search over decay in [0.10, 0.65] (step 0.02) minimizing BCE log-loss."""
    if len(review_history) < 50:
        return 0.1542

    samples: list[tuple[float, float, float]] = []
    for item in review_history:
        elapsed = item.get("elapsed_days", item.get("elapsed"))
        stability = item.get("stability", item.get("s"))
        if elapsed is None or stability is None:
            continue
        elapsed_f = float(elapsed)
        stability_f = float(stability)
        if elapsed_f < 0.0 or stability_f <= 0.0:
            continue

        if "rating" in item or "grade" in item:
            rating = int(item.get("rating", item.get("grade")))
            passed = 1.0 if rating >= 2 else 0.0
        elif "passed" in item:
            passed = 1.0 if bool(item["passed"]) else 0.0
        else:
            continue
        samples.append((elapsed_f, stability_f, passed))

    if len(samples) < 50:
        return 0.1542

    best_decay = 0.1542
    best_loss = float("inf")
    eps = 1e-7

    # 0.10 to 0.65 inclusive of 0.64 with step 0.02 -> 28 grid points
    for step in range(28):
        candidate = round(0.10 + step * 0.02, 2)
        total_loss = 0.0
        for elapsed_f, stability_f, y in samples:
            p = _clamp(retrievability(elapsed_f, stability_f, candidate), eps, 1.0 - eps)
            total_loss -= y * math.log(p) + (1.0 - y) * math.log(1.0 - p)
        avg_loss = total_loss / len(samples)
        if avg_loss < best_loss:
            best_loss = avg_loss
            best_decay = candidate

    return best_decay
