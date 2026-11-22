"""仪表盘统计：KPI、按天趋势、最近活动、主题概览。

全部是只读聚合。此前项目里没有任何按时间维度的统计，这部分从零算。
"""

from __future__ import annotations

import datetime as dt

from flask import g, jsonify, request
from sqlalchemy import func, select

from ...db.base import utcnow
from ...db.models import (
    Attempt,
    Concept,
    Conversation,
    Event,
    LearnerConcept,
    Misconception,
    Question,
    ReviewItem,
    Source,
    Topic,
)
from .. import deps
from . import api_bp
from .system import _is_admin


# 「最近活动」只显示结果，不显示流水线中间过程。
# 以前是事件流原样倒出来，于是每一次建图都会顶出「请求生成领域地图 →
# map → cartographer → 分出 N 个切面」三条只有开发看得懂的行，真正的
# 「地图生成完成」反而被淹掉。这里按事件类型白名单收口：完成 / 失败 /
# 用户主动动作才进活动流，调度与阶段日志一律过滤。
RESULT_EVENT_KINDS = frozenset(
    {
        "work.done",
        "work.error",
        "work.abandoned",
        "topic.created",
        "term.adopted",
        "interview.reported",
        "diagnose.saved",
        "diagnose.verified",
        "settings.updated",
    }
)


def _is_result_event(kind: str, level: str, message: str = "") -> bool:
    if kind in RESULT_EVENT_KINDS:
        return True
    # 任何 error 级事件都值得让用户看到，哪怕类型不在白名单里
    if (level or "") == "error":
        return True
    # 各 agent 自己的收尾总结（「造题完成：入库 36 题」「深挖完成：…」）
    # 比 work.done 的「examiner 完成」有用得多，留下这些，丢掉中间阶段日志。
    if kind.startswith("agent.") and ("完成" in (message or "") or "失败" in (message or "")):
        return True
    return False


@api_bp.get("/dashboard")
def dashboard():
    days = min(max(request.args.get("days", 14, type=int), 7), 90)
    now = utcnow()
    since = (now - dt.timedelta(days=days - 1)).replace(hour=0, minute=0, second=0, microsecond=0)

    uid = g.get("uid", "")  # 数据隔离：统计只算自己名下的

    def count(model, *where):
        with deps.db() as s:
            return s.scalar(select(func.count()).select_from(model).where(*where)) or 0

    # ReviewItem / LearnerConcept / Misconception 都直接带 user_id，过滤一次即可
    kpi_due = count(
        ReviewItem,
        ReviewItem.user_id == uid,
        ReviewItem.state == "active",
        ReviewItem.due_at <= now,
    )
    kpi_mastered = count(
        LearnerConcept, LearnerConcept.user_id == uid, LearnerConcept.mastery >= 0.8
    )
    kpi_tracked = count(LearnerConcept, LearnerConcept.user_id == uid)
    kpi_miscon = count(
        Misconception, Misconception.user_id == uid, Misconception.status != "resolved"
    )

    with deps.db() as s:
        attempts_period = s.scalars(
            select(Attempt).where(Attempt.user_id == uid, Attempt.created_at >= since)
        ).all()
        all_days = {
            a.created_at.strftime("%Y-%m-%d")
            for a in s.scalars(
                select(Attempt)
                .where(Attempt.user_id == uid)
                .order_by(Attempt.created_at.desc())
                .limit(2000)
            ).all()
        }
        # Event 没有 user_id，但带 topic_id —— 只取挂在我自己主题上的活动。
        # 一个主题都没有时就是空列表：宁可不显示，也不能把别人的活动流泄露出来。
        my_topic_ids = list(s.scalars(select(Topic.id).where(Topic.user_id == uid)).all())
        # 多取一些再过滤：白名单会扔掉大部分中间过程，只取 20 条可能一条
        # 结果事件都剩不下
        events = (
            s.scalars(
                select(Event)
                .where(Event.topic_id.in_(my_topic_ids))
                .order_by(Event.seq.desc())
                .limit(200)
            ).all()
            if my_topic_ids
            else []
        )
        events = [
            e
            for e in events
            if _is_result_event(e.kind or "", e.level or "", e.message or "")
        ][:20]
        # agent 已经给出带细节的收尾总结时，work.done 的「examiner 完成」是废话，去掉
        summary_seqs = [e.seq for e in events if (e.kind or "").startswith("agent.")]
        events = [
            e
            for e in events
            if not (
                e.kind == "work.done"
                and any(abs(e.seq - sq) <= 5 for sq in summary_seqs)
            )
        ]
        ev = [
            {
                "seq": e.seq,
                "kind": e.kind,
                "actor": e.actor,
                "level": e.level,
                "message": e.message,
                "created_at": e.created_at.isoformat() if e.created_at else None,
            }
            for e in events
        ]

        per_topic = []
        for t in s.scalars(
            select(Topic)
            .where(Topic.user_id == uid)
            .order_by(Topic.created_at.desc())
            .limit(8)
        ).all():
            ccount = (
                s.scalar(select(func.count()).select_from(Concept).where(Concept.topic_id == t.id))
                or 0
            )
            per_topic.append(
                {
                    "id": t.id,
                    "name": t.name,
                    "concepts": ccount,
                    "has_map": bool(t.map_json),
                    "evidence": t.map_evidence_level or "E0",
                }
            )

    buckets = {}
    for i in range(days):
        d = (since + dt.timedelta(days=i)).strftime("%Y-%m-%d")
        buckets[d] = {"date": d, "attempts": 0, "score_sum": 0.0, "scored": 0, "minutes": 0}
    for a in attempts_period:
        b = buckets.get(a.created_at.strftime("%Y-%m-%d"))
        if not b:
            continue
        b["attempts"] += 1
        if a.score is not None:
            b["score_sum"] += float(a.score)
            b["scored"] += 1
        if a.time_spent:
            b["minutes"] += int(a.time_spent) // 60
    trend = [
        {
            "date": b["date"],
            "attempts": b["attempts"],
            "avg_score": round(b["score_sum"] / b["scored"], 3) if b["scored"] else None,
            "minutes": b["minutes"],
        }
        for b in (buckets[d] for d in sorted(buckets))
    ]

    # 连续天数：从今天往前数，哪天练过就算，断一天即止
    streak = 0
    cur = now.date()
    while cur.strftime("%Y-%m-%d") in all_days:
        streak += 1
        cur -= dt.timedelta(days=1)

    scored_all = [float(a.score) for a in attempts_period if a.score is not None]
    week_attempts = sum(1 for a in attempts_period if (now - a.created_at).days < 7)

    owned_topics = select(Topic.id).where(Topic.user_id == uid)
    kpi = {
        "topics": count(Topic, Topic.user_id == uid),
        "concepts": count(Concept, Concept.topic_id.in_(owned_topics)),
        "sources": count(Source, Source.topic_id.in_(owned_topics)),
        "questions": count(Question, Question.topic_id.in_(owned_topics)),
        # 只统计「对话」页的会话：学习舱会话（mode=study）不算，否则总览数虚高
        "conversations": count(
            Conversation,
            (Conversation.user_id == uid) & (Conversation.mode != "study"),
        ),
        "due_now": kpi_due,
        "mastered": kpi_mastered,
        "tracked": kpi_tracked,
        "misconceptions": kpi_miscon,
        "attempts_period": len(attempts_period),
        "attempts_7d": week_attempts,
        "avg_score": round(sum(scored_all) / len(scored_all), 3) if scored_all else None,
        "streak_days": streak,
    }
    return jsonify(
        {"ok": True, "days": days, "kpi": kpi, "trend": trend, "events": ev, "topics": per_topic}
    )


@api_bp.get("/llm/usage")
def llm_usage():
    """模型调用账本：最近 N 天次数、平均耗时、按天分布。

    所有真实 LLM 调用（含出题/判分/报告/后台任务）都由客户端统一记账，
    并按 user_id 隔离：管理员看全库，普通账号只看自己的调用。
    """
    from ...db.models import LLMUsage

    days = min(max(request.args.get("days", 14, type=int), 7), 90)
    uid = g.get("uid", "")
    admin = _is_admin()
    now = utcnow()
    since = (now - dt.timedelta(days=days - 1)).replace(hour=0, minute=0, second=0, microsecond=0)

    with deps.db() as s:
        stmt = select(LLMUsage).where(LLMUsage.created_at >= since)
        rec_stmt = select(LLMUsage).order_by(LLMUsage.created_at.desc())
        if not admin:
            stmt = stmt.where(LLMUsage.user_id == uid)
            rec_stmt = rec_stmt.where(LLMUsage.user_id == uid)
        rows = s.scalars(stmt).all()
        recent = s.scalars(rec_stmt.limit(15)).all()

    rec = [
        {
            "model": r.model,
            "kind": r.kind,
            "latency_ms": r.latency_ms,
            "ok": bool(r.ok),
            "user_id": r.user_id or "",
            "profile": r.profile or "",
            "reasoning_effort": r.reasoning_effort or "",
            "created_at": r.created_at.isoformat() if r.created_at else None,
        }
        for r in recent
    ]

    buckets = {}
    for i in range(days):
        d = (since + dt.timedelta(days=i)).strftime("%Y-%m-%d")
        buckets[d] = {"date": d, "calls": 0, "latency_sum": 0, "fail": 0, "chars": 0}
    for r in rows:
        b = buckets.get(r.created_at.strftime("%Y-%m-%d"))
        if not b:
            continue
        b["calls"] += 1
        b["latency_sum"] += r.latency_ms or 0
        b["chars"] += (r.prompt_chars or 0) + (r.reply_chars or 0)
        if not r.ok:
            b["fail"] += 1

    trend = [
        {
            "date": b["date"],
            "calls": b["calls"],
            "avg_latency": round(b["latency_sum"] / b["calls"]) if b["calls"] else 0,
            "fail": b["fail"],
            "chars": b["chars"],
        }
        for b in (buckets[d] for d in sorted(buckets))
    ]
    avg = round(sum(r.latency_ms or 0 for r in rows) / len(rows)) if rows else 0
    payload = {
        "ok": True,
        "scope": "admin" if admin else "self",
        "days": days,
        "summary": {
            "calls": len(rows),
            "avg_latency_ms": avg,
            "fail": sum(1 for r in rows if not r.ok),
            "chars": sum((r.prompt_chars or 0) + (r.reply_chars or 0) for r in rows),
        },
        "trend": trend,
        "recent": rec,
    }
    return jsonify(payload)
