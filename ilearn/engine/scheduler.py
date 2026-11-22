"""复习调度：SM-2 简化版 + 优先级排序（文档 6.6）。

纯函数，不碰 Web 也不碰 LLM，方便单测。

初始阶梯：10 分钟 → 1 天 → 3 天 → 7 天 → 14 天 → 30 天
"""

from __future__ import annotations

import datetime

from sqlalchemy import select

from ..db.base import utcnow
from ..db.models import Concept, ReviewItem

# 初始阶梯（天）
LADDER_DAYS = [1 / 144.0, 1.0, 3.0, 7.0, 14.0, 30.0]


def next_interval(interval_days: float, score: float, ease: float, lapses: int) -> tuple[float, float, int]:
    """返回 (新间隔, 新 ease, 新 lapses)。"""
    if score >= 0.8:
        interval = max(interval_days * ease, LADDER_DAYS[1])
        ease = min(2.8, ease + 0.05)
    elif score >= 0.5:
        interval = max(interval_days * 1.2, LADDER_DAYS[1])
        ease = max(1.3, ease - 0.10)
    else:
        interval = 0.5
        ease = max(1.3, ease - 0.20)
        lapses += 1
    return interval, ease, lapses


def initial_interval(step: int = 0) -> float:
    return LADDER_DAYS[min(step, len(LADDER_DAYS) - 1)]


def schedule_next(item: ReviewItem, score: float) -> ReviewItem:
    """就地更新一条复习项并安排下次时间。连续两次失败退出间隔队列。"""
    interval, ease, lapses = next_interval(item.interval_days, score, item.ease, item.lapses)
    item.interval_days = interval
    item.ease = ease
    item.lapses = lapses
    item.last_score = score
    item.due_at = utcnow() + datetime.timedelta(days=interval)
    if lapses >= 2 and score < 0.5:
        # 退出间隔队列，回到"补丁 + 重新诊断"
        item.state = "suspended"
    return item


def priority(
    due_at: datetime.datetime,
    centrality: float = 0.5,
    has_misconception: bool = False,
    goal_relevance: str = "must",
) -> float:
    """priority = 0.40*urgency + 0.30*centrality + 0.20*误解 + 0.10*目标相关。"""
    days = (due_at - utcnow()).total_seconds() / 86400.0
    urgency = max(0.0, min(1.0, 1 - days / 3))
    rel = {"must": 1.0, "nice": 0.5, "not_now": 0.0}.get(goal_relevance, 0.5)
    return (
        0.40 * urgency
        + 0.30 * centrality
        + 0.20 * (1.0 if has_misconception else 0.0)
        + 0.10 * rel
    )


def due_items(session, user_id: str = "", limit: int = 20, topic_id: str | None = None) -> list[ReviewItem]:
    """取到期复习项。每日截断，不返回总积压（文档 6.6）。

    topic_id 给定时只取该主题的概念 —— 复习别的主题到期项只会让人困惑。
    """
    now = utcnow()
    stmt = select(ReviewItem).where(
        ReviewItem.user_id == user_id,
        ReviewItem.state == "active",
        ReviewItem.due_at <= now,
    )
    if topic_id:
        stmt = stmt.join(Concept, Concept.id == ReviewItem.concept_id).where(
            Concept.topic_id == topic_id
        )
    stmt = stmt.order_by(ReviewItem.due_at.asc()).limit(limit)
    return list(session.scalars(stmt))


def due_count(session, user_id: str = "") -> int:
    from sqlalchemy import func

    now = utcnow()
    return int(
        session.scalar(
            select(func.count())
            .select_from(ReviewItem)
            .where(
                ReviewItem.user_id == user_id,
                ReviewItem.state == "active",
                ReviewItem.due_at <= now,
            )
        )
        or 0
    )
