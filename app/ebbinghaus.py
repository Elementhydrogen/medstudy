from __future__ import annotations

import math
import random
from datetime import datetime, timedelta, timezone

# 经典艾宾浩斯遗忘曲线时间节点（单位：分钟）
EBBINGHAUS_STAGES: dict[int, int] = {
    0: 0,      # 新词/未学
    1: 5,      # 5分钟 · 瞬时巩固
    2: 30,     # 30分钟 · 短期巩固
    3: 720,    # 12小时 · 当日回顾
    4: 1440,   # 1天 · 第1遗忘点
    5: 2880,   # 2天 · 第2遗忘点
    6: 5760,   # 4天 · 第3遗忘点
    7: 10080,  # 7天 · 长期过渡
    8: 21600,  # 15天 · 长期巩固
    9: 43200,  # 30天 · 深度记忆
    10: 86400, # 60天 · 持久保持
}

STAGE_DESCRIPTIONS: dict[int, str] = {
    0: "未学习",
    1: "第1阶段 · 5分钟",
    2: "第2阶段 · 30分钟",
    3: "第3阶段 · 12小时",
    4: "第4阶段 · 1天",
    5: "第5阶段 · 2天",
    6: "第6阶段 · 4天",
    7: "第7阶段 · 7天",
    8: "第8阶段 · 15天",
    9: "第9阶段 · 30天",
    10: "第10阶段 · 60天",
}


def format_minutes_label(minutes: int) -> str:
    if minutes <= 0:
        return "立即"
    if minutes < 60:
        return f"{minutes}分钟"
    if minutes < 1440:
        return f"{max(1, round(minutes / 60))}小时"
    return f"{max(1, round(minutes / 1440))}天"


def stage_label(stage: int) -> str:
    s = max(0, min(10, int(stage or 0)))
    return STAGE_DESCRIPTIONS.get(s, "第10阶段 · 60天")


def estimate_retention(
    stage: int,
    last_reviewed_at: str | None,
    last_interval_minutes: int,
    now: datetime | None = None,
) -> int | None:
    """Estimate current memory retention (0..100%) using Ebbinghaus exponential decay.
    Calibrated so retention is ~80% when elapsed time == scheduled interval.
    Returns None for unreviewed (stage 0) cards.
    """
    if not stage or stage <= 0 or not last_reviewed_at:
        return None
    if now is None:
        now = datetime.now(timezone.utc)
    try:
        reviewed_dt = datetime.fromisoformat(last_reviewed_at)
        if reviewed_dt.tzinfo is None:
            reviewed_dt = reviewed_dt.replace(tzinfo=timezone.utc)
    except ValueError:
        return None

    elapsed_min = max(0.0, (now - reviewed_dt).total_seconds() / 60.0)
    interval = max(5.0, float(last_interval_minutes or EBBINGHAUS_STAGES.get(stage, 5)))
    # R(t) = exp(-t / S), where R(interval) = 0.80 => S = interval / (-ln(0.80))
    stability = interval / 0.2231435513142097
    retention = math.exp(-elapsed_min / stability)
    return max(5, min(100, round(retention * 100)))


def _next_stage_for_rating(stage: int, rating: int, lapses: int = 0) -> int:
    s = max(0, min(10, int(stage or 0)))
    hard = int(lapses or 0) >= 3  # 反复遗忘的难卡，爬升更保守
    if rating == 1:  # 忘记：成熟卡不完全清零，保留部分进度重新学
        if s >= 9:
            return 3
        if s >= 6:
            return 2
        return 1
    if rating == 2:  # 模糊：高阶段退得更多，避免间隔过长
        if s <= 1:
            return 1
        if s == 2:
            return 2
        if s >= 8:
            return s - 2
        return max(2, s - 1)
    if rating == 3:  # 认识
        return min(10, s + 1)
    if rating == 4:  # 太简单/斩：难卡不跳级
        if s == 0:
            return 4
        return min(10, s + (1 if hard else 2))
    raise ValueError("rating must be between 1 and 4")


def preview_ebbinghaus(stage: int) -> dict[str, str]:
    # 基础间隔预览；实际间隔还会叠加难卡/逾期/抖动调整，toast 显示实际值
    out = {}
    for r in (1, 2, 3, 4):
        minutes = EBBINGHAUS_STAGES[_next_stage_for_rating(stage, r)]
        if r == 1:
            minutes = min(minutes, 60)
        out[str(r)] = format_minutes_label(minutes)
    return out


def _parse_dt(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def schedule_ebbinghaus(
    stage: int,
    lapses: int,
    rating: int,
    now: datetime | None = None,
    due_at: str | None = None,
    last_interval_minutes: int = 0,
) -> dict:
    """Schedule next review: Ebbinghaus stage ladder plus per-card adjustments.

    On top of the fixed stage ladder:
    - hard cards (lapses >= 3) get shorter intervals and no stage skipping;
    - remembering a card late (overdue) earns a longer next interval,
      because recalling after a longer gap means a stronger memory;
    - mature cards (stage 10) keep growing past 60 days, capped at 120;
    - intervals of a day or more get a small random fuzz so cards learned
      together do not all come due at the same moment;
    - a forgotten mature card relearns within the hour instead of waiting
      for its (retained) stage interval.
    """
    if now is None:
        now = datetime.now(timezone.utc)

    cur_stage = max(0, min(10, int(stage or 0)))
    cur_lapses = int(lapses or 0)
    next_stage = _next_stage_for_rating(cur_stage, rating, cur_lapses)
    interval_minutes = float(EBBINGHAUS_STAGES[next_stage])
    lapse_count = cur_lapses + (1 if rating == 1 else 0)

    if rating == 1:
        # 再学习步：不管保留到哪个阶段，先在 1 小时内再见一次
        interval_minutes = min(interval_minutes, 60.0)
    else:
        # 成熟卡突破 60 天上限：按上次实际间隔继续拉长，封顶 120 天，
        # 保证考前不会消失太久
        if cur_stage >= 10 and rating >= 3:
            prev = max(float(last_interval_minutes or 0), float(EBBINGHAUS_STAGES[10]))
            growth = 1.5 if rating == 3 else 1.8
            interval_minutes = min(prev * growth, 120 * 1440.0)

        # 难卡降速：忘得越多次，下次间隔越短
        if cur_lapses >= 5:
            interval_minutes *= 0.55
        elif cur_lapses >= 3:
            interval_minutes *= 0.7

        # 逾期补偿：迟到还记得，说明记忆更牢，下次可以隔更久
        due_dt = _parse_dt(due_at)
        if rating >= 3 and due_dt is not None and now > due_dt:
            prev_interval = max(60.0, float(last_interval_minutes or EBBINGHAUS_STAGES[cur_stage] or 60))
            overdue_ratio = (now - due_dt).total_seconds() / 60.0 / prev_interval
            interval_minutes *= 1.0 + min(0.5, 0.25 * overdue_ratio)

        # 间隔抖动：避免同一批学的卡同一时刻扎堆到期
        if interval_minutes >= 7 * 1440:
            interval_minutes *= random.uniform(0.88, 1.12)
        elif interval_minutes >= 1440:
            interval_minutes *= random.uniform(0.92, 1.08)

    if cur_stage >= 10 and rating >= 3:
        interval_minutes = min(interval_minutes, 120 * 1440.0)
    interval_minutes = max(5, int(round(interval_minutes)))
    due = now + timedelta(minutes=interval_minutes)

    if rating == 1:
        requeue = True
    elif rating == 2:
        requeue = next_stage <= 2
    elif rating == 3:
        requeue = next_stage <= 2
    else:  # rating == 4
        requeue = False

    return {
        "stage": next_stage,
        "interval_minutes": interval_minutes,
        "interval_days": max(0, round(interval_minutes / 1440)),
        "lapses": lapse_count,
        "due_at": due.isoformat(),
        "last_reviewed_at": now.isoformat(),
        "interval_label": format_minutes_label(interval_minutes),
        "stage_label": "再学习 · 保留进度" if rating == 1 and next_stage > 1 else stage_label(next_stage),
        "requeue": requeue,
    }
