from __future__ import annotations

from datetime import datetime, timedelta, timezone


def format_interval_label(days: int, is_relearn: bool = False) -> str:
    if is_relearn or days <= 0:
        return "10分钟"
    if days == 1:
        return "1天"
    if days < 30:
        return f"{days}天"
    months = round(days / 30, 1)
    if months.is_integer():
        return f"{int(months)}个月"
    return f"{months}个月"


def schedule_card(
    ease_factor: float,
    interval_days: int,
    repetitions: int,
    lapses: int,
    rating: int,
    now: datetime | None = None,
) -> dict:
    """Compute next SM-2 scheduling state for ratings 1..4 (忘记/模糊/认识/秒杀)."""
    if now is None:
        now = datetime.now(timezone.utc)

    ef = float(ease_factor or 2.5)
    interval = int(interval_days or 0)
    reps = int(repetitions or 0)
    lapse_count = int(lapses or 0)

    if rating == 1:  # 忘记
        reps = 0
        interval = 0
        lapse_count += 1
        ef = max(1.3, round(ef - 0.2, 2))
        due = now + timedelta(minutes=10)
        label = "10分钟"
    elif rating == 2:  # 模糊
        interval = 1 if reps == 0 else max(1, round(interval * 1.2))
        reps = max(1, reps)
        ef = max(1.3, round(ef - 0.15, 2))
        due = now + timedelta(days=interval)
        label = format_interval_label(interval)
    elif rating == 3:  # 认识
        if reps == 0:
            interval = 1
        elif reps == 1:
            interval = 3
        else:
            interval = max(1, round(interval * ef))
        reps += 1
        due = now + timedelta(days=interval)
        label = format_interval_label(interval)
    elif rating == 4:  # 秒杀
        interval = 4 if reps == 0 else max(1, round(interval * ef * 1.3))
        reps += 1
        ef = round(ef + 0.15, 2)
        due = now + timedelta(days=interval)
        label = format_interval_label(interval)
    else:
        raise ValueError("rating must be between 1 and 4")

    return {
        "ease_factor": ef,
        "interval_days": interval,
        "repetitions": reps,
        "lapses": lapse_count,
        "due_at": due.isoformat(),
        "last_reviewed_at": now.isoformat(),
        "interval_label": label,
    }
