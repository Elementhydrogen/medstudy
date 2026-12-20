"""NeuroMem Brain Personalizer: Empirical Bayes / MAP calibration & subject profiles.

Zero external dependencies (Python 3.10+ standard library only).
"""

from __future__ import annotations

from datetime import datetime
import math
from typing import Any, Mapping, Optional, Sequence

try:
    from .neuromem import FSRS6_DEFAULT_WEIGHTS, TZ_UTC8, _clamp, _parse_datetime, _to_utc8, retrievability
except ImportError:
    from neuromem import FSRS6_DEFAULT_WEIGHTS, TZ_UTC8, _clamp, _parse_datetime, _to_utc8, retrievability

__all__ = [
    "SUBJECT_PROFILES",
    "calibrate_user_brain",
    "update_online_rt_ema",
    "get_subject_profile",
]

SUBJECT_PROFILES: dict[str, dict[str, Any]] = {
    "vocab": {
        "label": "英语单词",
        "rt_baseline_ms": 2400.0,
        "target_retention": 0.90,
        "sleep_weight": 1.0,
        "deadline_weight": 1.0,
        "interference_weight": 1.25,
        "specialty_tag": "词形抗干扰 · 快提取",
    },
    "anatomy": {
        "label": "解剖学",
        "rt_baseline_ms": 4200.0,
        "target_retention": 0.92,
        "sleep_weight": 1.05,
        "deadline_weight": 1.05,
        "interference_weight": 1.15,
        "specialty_tag": "结构毗邻 · 精准识图",
    },
    "physiology": {
        "label": "生理学",
        "rt_baseline_ms": 5200.0,
        "target_retention": 0.91,
        "sleep_weight": 1.15,
        "deadline_weight": 1.05,
        "interference_weight": 0.95,
        "specialty_tag": "机制通路 · 因果记忆",
    },
    "politics": {
        "label": "政治",
        "rt_baseline_ms": 6500.0,
        "target_retention": 0.93,
        "sleep_weight": 0.95,
        "deadline_weight": 1.25,
        "interference_weight": 0.90,
        "specialty_tag": "考点辨析 · 考期冲刺",
    },
}

_DECAY_MIN = 0.06
_DECAY_MAX = 0.45
_SCALE_MIN = 0.55
_SCALE_MAX = 1.80
_RT_MIN_MS = 600.0
_RT_MAX_MS = 20000.0
_PRIOR_DECAY_DEFAULT = 0.1542
_LAMBDA_PRIOR = 6.0


def get_subject_profile(subject: str) -> dict[str, Any]:
    """Return a copy of the subject profile, defaulting to 'vocab'."""
    profile = SUBJECT_PROFILES.get(subject, SUBJECT_PROFILES["vocab"])
    return dict(profile)


def _approx_next_stability(stability: float, rating: int) -> float:
    """Approximate post-review stability for legacy logs missing stability_after."""
    if rating == 1:
        return max(0.3, stability * 0.4)
    if rating == 2:
        return max(0.5, stability * 1.2)
    if rating == 3:
        return max(1.0, stability * 2.1)
    return max(1.5, stability * 3.0)


def _golden_section_min(fn: Any, low: float, high: float, tol: float = 1e-4, max_iter: int = 35) -> float:
    """1D golden-section minimization on [low, high]."""
    inv_phi = (math.sqrt(5.0) - 1.0) / 2.0
    a = low
    b = high
    c = b - inv_phi * (b - a)
    d = a + inv_phi * (b - a)
    fc = fn(c)
    fd = fn(d)
    for _ in range(max_iter):
        if abs(b - a) < tol:
            break
        if fc < fd:
            b = d
            d = c
            fd = fc
            c = b - inv_phi * (b - a)
            fc = fn(c)
        else:
            a = c
            c = d
            fc = fd
            d = a + inv_phi * (b - a)
            fd = fn(d)
    return (a + b) / 2.0


def _quantile(sorted_vals: Sequence[float], q: float) -> float:
    n = len(sorted_vals)
    if n == 0:
        return 0.0
    if n == 1:
        return float(sorted_vals[0])
    pos = q * (n - 1)
    lo = int(math.floor(pos))
    hi = int(math.ceil(pos))
    if lo == hi:
        return float(sorted_vals[lo])
    frac = pos - lo
    return float(sorted_vals[lo]) * (1.0 - frac) + float(sorted_vals[hi]) * frac


def _safe_parse_dt(val: Any) -> Optional[datetime]:
    if val is None:
        return None
    try:
        return _parse_datetime(val, default_tz=TZ_UTC8)
    except (TypeError, ValueError):
        return None


def _calibration_stage(total_reviews: int) -> tuple[str, int]:
    if total_reviews < 10:
        return "cold", 10
    if total_reviews < 50:
        if total_reviews < 20:
            next_at = 20
        elif total_reviews < 35:
            next_at = 35
        else:
            next_at = 50
        return "warming", next_at
    return "personalized", ((total_reviews // 25) + 1) * 25


def _build_brain_summary(
    total_reviews: int,
    w_decay: float,
    prior_decay: float,
    stability_scale: float,
    rt_median_ms: float,
    rt_baseline_ms: float,
    peak_hours: Sequence[int],
) -> str:
    if total_reviews < 10:
        return f"样本积累中（{total_reviews}/10），当前沿用人群先验曲线，继续复习后将自动校准专属参数。"

    if w_decay < prior_decay - 0.02 or stability_scale > 1.12:
        decay_desc = "记忆保持偏稳固，遗忘速度慢于人群均值"
    elif w_decay > prior_decay + 0.02 or stability_scale < 0.88:
        decay_desc = "遗忘速度偏快，建议加密早期复习间隔"
    else:
        decay_desc = "遗忘曲线接近人群均值"

    if rt_median_ms < rt_baseline_ms * 0.85:
        rt_desc = "提取反应较快"
    elif rt_median_ms > rt_baseline_ms * 1.15:
        rt_desc = "提取偏慢，建议注重深度编码"
    else:
        rt_desc = "提取速度适中"

    if peak_hours:
        hours_str = "、".join(f"{h}:00" for h in peak_hours)
        return f"{decay_desc}；{rt_desc}；黄金记忆时段为 {hours_str}。"
    return f"{decay_desc}；{rt_desc}。"


def calibrate_user_brain(
    logs: Sequence[Mapping[str, Any]],
    subject: str = "all",
    prior_weights: Optional[Sequence[float]] = None,
) -> dict[str, Any]:
    """Calibrate personal memory parameters via Empirical Bayes / MAP optimization."""
    prior_decay = (
        float(prior_weights[20])
        if prior_weights is not None and len(prior_weights) == 21
        else _PRIOR_DECAY_DEFAULT
    )
    prior_decay = _clamp(prior_decay, _DECAY_MIN, _DECAY_MAX)

    rt_baseline_ms = (
        2800.0
        if subject == "all"
        else float(SUBJECT_PROFILES.get(subject, SUBJECT_PROFILES["vocab"])["rt_baseline_ms"])
    )

    # Filter by subject (only when log contains a non-None subject key) and valid rating
    filtered: list[tuple[int, Optional[datetime], Mapping[str, Any]]] = []
    for idx, log in enumerate(logs):
        if subject != "all" and "subject" in log and log.get("subject") is not None:
            if log.get("subject") != subject:
                continue
        raw_rating = log.get("rating", log.get("grade"))
        if raw_rating is None:
            continue
        try:
            rating = int(raw_rating)
        except (TypeError, ValueError):
            continue
        if rating not in (1, 2, 3, 4):
            continue
        dt = _safe_parse_dt(log.get("reviewed_at"))
        filtered.append((idx, dt, log))

    # Sort chronologically where timestamps are available
    filtered.sort(key=lambda item: (0 if item[1] is not None else 1, item[1] or datetime.min.replace(tzinfo=TZ_UTC8), item[0]))

    total_reviews = len(filtered)

    # Chronological reconstruction per card_id + stats collection
    card_tracker: dict[Any, tuple[Optional[datetime], float]] = {}
    fit_samples: list[tuple[float, float, float]] = []  # (elapsed_days, stability_before, y)
    rt_values: list[float] = []
    hour_counts = [0] * 24
    hour_passed = [0] * 24

    lapse_count = 0
    hard_count = 0

    # Session tracking for fatigue_slope
    early_outcomes: list[float] = []
    late_outcomes: list[float] = []
    last_session_dt: Optional[datetime] = None
    session_idx = 0

    for _, dt, log in filtered:
        rating = int(log.get("rating", log.get("grade")))
        y = 1.0 if rating > 1 else 0.0
        if rating == 1:
            lapse_count += 1
        elif rating == 2:
            hard_count += 1

        # Circadian UTC+8
        if dt is not None:
            dt8 = _to_utc8(dt)
            h = dt8.hour
            hour_counts[h] += 1
            if rating > 1:
                hour_passed[h] += 1

            # Session boundary: > 30 min gap
            if last_session_dt is None or (dt8 - last_session_dt).total_seconds() > 1800.0:
                session_idx = 1
            else:
                session_idx += 1
            last_session_dt = dt8
        else:
            session_idx += 1

        step_val = log.get("session_step")
        step = int(step_val) if step_val is not None else session_idx
        if step <= 15:
            early_outcomes.append(y)
        elif step > 25:
            late_outcomes.append(y)

        # Response time
        raw_rt = log.get("response_time_ms")
        if raw_rt is not None:
            try:
                rt_f = float(raw_rt)
                if rt_f > 0.0:
                    rt_values.append(_clamp(rt_f, _RT_MIN_MS, _RT_MAX_MS))
            except (TypeError, ValueError):
                pass

        # Reconstruct (stability_before, elapsed_days)
        raw_sb = log.get("stability_before")
        raw_sa = log.get("stability_after")
        raw_ed = log.get("elapsed_days")
        card_id = log.get("card_id")

        sb: Optional[float] = float(raw_sb) if raw_sb is not None else None
        ed: Optional[float] = float(raw_ed) if raw_ed is not None else None

        prev_dt: Optional[datetime] = None
        prev_s: Optional[float] = None
        if card_id is not None and card_id in card_tracker:
            prev_dt, prev_s = card_tracker[card_id]

        if ed is None and dt is not None and prev_dt is not None:
            ed = max(0.0, (_to_utc8(dt) - _to_utc8(prev_dt)).total_seconds() / 86400.0)
        if sb is None and prev_s is not None:
            sb = prev_s

        if ed is not None and sb is not None and ed > 0.0 and sb > 0.0:
            fit_samples.append((ed, sb, y))

        if card_id is not None:
            if raw_sa is not None and float(raw_sa) > 0.0:
                next_s = float(raw_sa)
            elif prev_s is None:
                next_s = 1.0
            else:
                base_s = sb if (sb is not None and sb > 0.0) else prev_s
                next_s = _approx_next_stability(base_s, rating)
            card_tracker[card_id] = (dt if dt is not None else prev_dt, next_s)

    # MAP optimization for (w_decay, stability_scale)
    eps = 1e-7
    n_fit = len(fit_samples)

    def _avg_bce(decay_val: float, scale_val: float) -> float:
        if n_fit == 0:
            return 0.0
        total = 0.0
        for ed_f, sb_f, y_f in fit_samples:
            p = _clamp(retrievability(ed_f, sb_f * scale_val, decay=decay_val), eps, 1.0 - eps)
            total -= y_f * math.log(p) + (1.0 - y_f) * math.log(1.0 - p)
        return total / n_fit

    if n_fit == 0:
        w_decay = prior_decay
        stability_scale = 1.0
        prior_log_loss = 0.0
        personal_log_loss = 0.0
        improvement_pct = 0.0
    else:
        prior_log_loss = _avg_bce(prior_decay, 1.0)

        def _map_objective(decay_val: float, scale_val: float) -> float:
            bce_sum = _avg_bce(decay_val, scale_val) * n_fit
            prior_pen = _LAMBDA_PRIOR * (
                ((decay_val - prior_decay) / 0.15) ** 2 + ((scale_val - 1.0) / 0.35) ** 2
            )
            return bce_sum + prior_pen

        w_decay = prior_decay
        stability_scale = 1.0
        for _ in range(4):
            w_decay = _golden_section_min(
                lambda d: _map_objective(d, stability_scale),
                _DECAY_MIN,
                _DECAY_MAX,
            )
            stability_scale = _golden_section_min(
                lambda s: _map_objective(w_decay, s),
                _SCALE_MIN,
                _SCALE_MAX,
            )

        personal_log_loss = _avg_bce(w_decay, stability_scale)
        improvement_pct = (
            ((prior_log_loss - personal_log_loss) / prior_log_loss) * 100.0
            if prior_log_loss > 0.0
            else 0.0
        )

    # Difficulty bias shrunk by N / (N + 15.0)
    if total_reviews == 0:
        difficulty_bias = 0.0
    else:
        shrink = total_reviews / (total_reviews + 15.0)
        hard_rate = hard_count / total_reviews
        if n_fit > 0:
            emp_lapse = sum(1.0 - y_f for _, _, y_f in fit_samples) / n_fit
            exp_lapse = sum(
                1.0 - retrievability(ed_f, sb_f * stability_scale, decay=w_decay)
                for ed_f, sb_f, _ in fit_samples
            ) / n_fit
            raw_bias = ((emp_lapse - exp_lapse) + 0.25 * (hard_rate - 0.15)) * 4.0
        else:
            emp_lapse_all = lapse_count / total_reviews
            raw_bias = ((emp_lapse_all - 0.10) + 0.30 * (hard_rate - 0.15)) * 4.0
        difficulty_bias = _clamp(raw_bias * shrink, -1.5, 1.5)

    # Personal RT median & IQR
    n_rt = len(rt_values)
    if n_rt == 0:
        rt_median_ms = rt_baseline_ms
        rt_iqr_ms = round(rt_baseline_ms * 0.35, 1)
    else:
        rt_sorted = sorted(rt_values)
        emp_median = _quantile(rt_sorted, 0.50)
        emp_iqr = _quantile(rt_sorted, 0.75) - _quantile(rt_sorted, 0.25)
        weight = min(1.0, n_rt / 15.0)
        rt_median_ms = _clamp(weight * emp_median + (1.0 - weight) * rt_baseline_ms, _RT_MIN_MS, _RT_MAX_MS)
        rt_iqr_ms = _clamp(emp_iqr, 0.0, _RT_MAX_MS)

    # Fatigue slope
    if len(early_outcomes) >= 3 and len(late_outcomes) >= 3:
        early_acc = sum(early_outcomes) / len(early_outcomes)
        late_acc = sum(late_outcomes) / len(late_outcomes)
        fatigue_slope = round(late_acc - early_acc, 4)
    else:
        fatigue_slope = 0.0

    # Circadian profile
    hourly_stats: list[dict[str, Any]] = []
    peak_candidates: list[tuple[float, int, int]] = []
    for h in range(24):
        cnt = hour_counts[h]
        acc = round(hour_passed[h] / cnt, 4) if cnt > 0 else None
        hourly_stats.append({"hour": h, "count": cnt, "accuracy": acc})
        if cnt >= 3 and acc is not None:
            peak_candidates.append((acc, cnt, -h))
    peak_candidates.sort(reverse=True)
    peak_hours = [-item[2] for item in peak_candidates[:3]]

    calibration_stage, next_auto_at = _calibration_stage(total_reviews)

    curve_points = [
        {
            "day": t,
            "personal_r": round(retrievability(float(t), 7.0 * stability_scale, decay=w_decay) * 100.0, 1),
            "population_r": round(retrievability(float(t), 7.0, decay=prior_decay) * 100.0, 1),
        }
        for t in (0, 1, 2, 4, 7, 14, 30)
    ]

    brain_summary = _build_brain_summary(
        total_reviews=total_reviews,
        w_decay=w_decay,
        prior_decay=prior_decay,
        stability_scale=stability_scale,
        rt_median_ms=rt_median_ms,
        rt_baseline_ms=rt_baseline_ms,
        peak_hours=peak_hours,
    )

    return {
        "subject": subject,
        "total_reviews": total_reviews,
        "fit_reviews": n_fit,
        "calibration_stage": calibration_stage,
        "next_auto_at": next_auto_at,
        "w_decay": round(w_decay, 4),
        "stability_scale": round(stability_scale, 4),
        "difficulty_bias": round(difficulty_bias, 4),
        "rt_median_ms": round(rt_median_ms, 1),
        "rt_iqr_ms": round(rt_iqr_ms, 1),
        "fatigue_slope": fatigue_slope,
        "peak_hours": peak_hours,
        "hourly_stats": hourly_stats,
        "prior_log_loss": round(prior_log_loss, 6),
        "personal_log_loss": round(personal_log_loss, 6),
        "improvement_pct": round(improvement_pct, 2),
        "curve_points": curve_points,
        "brain_summary": brain_summary,
    }


def update_online_rt_ema(
    prev_median_ms: float,
    new_rt_ms: Optional[float],
    count: int,
    subject: str = "vocab",
) -> float:
    """Update personal response-time EMA smoothly, clamped to [600.0, 20000.0]."""
    baseline = float(SUBJECT_PROFILES.get(subject, SUBJECT_PROFILES["vocab"])["rt_baseline_ms"])
    base = float(prev_median_ms) if prev_median_ms > 0.0 else baseline
    base = _clamp(base, _RT_MIN_MS, _RT_MAX_MS)
    if new_rt_ms is None or float(new_rt_ms) <= 0.0:
        return round(base, 1)
    rt_clamped = _clamp(float(new_rt_ms), _RT_MIN_MS, _RT_MAX_MS)
    alpha = _clamp(2.0 / (max(1, int(count)) + 4.0), 0.05, 0.35)
    updated = (1.0 - alpha) * base + alpha * rt_clamped
    return round(_clamp(updated, _RT_MIN_MS, _RT_MAX_MS), 1)
