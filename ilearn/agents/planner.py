"""planner —— 决定下一步学什么。

硬规则 1：**不回答具体问题**（那是 tutor 的活）。
先复习到期项，再学新点，最后必须输出一次（文档 6.3）。复习 ≤ 40%。
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import select

from ..db.models import Concept, LearnerConcept, LearnerProfile, Topic
from ..engine import scheduler
from .base import Agent

# 三档时间预算（文档 6.3）
BUDGET = {
    10: {"reviews": 3, "lessons": 1, "outputs": 0},
    30: {"reviews": 5, "lessons": 1, "outputs": 1},
    60: {"reviews": 8, "lessons": 2, "outputs": 2},
}


class PlannerAgent(Agent):
    name = "planner"
    display = "规划者"
    duty = "根据目标和学习者模型生成下一轮任务；不回答具体问题"

    def run(self, payload: dict[str, Any]) -> dict[str, Any]:
        topic_id = payload.get("topic_id") or None
        with self.session() as s:
            topic = s.get(Topic, topic_id) if topic_id else None
            # 前台请求带当前账号 uid；后台任务没有请求上下文，从主题反推。
            # 拿不到归属者时绝不退化成全库查询。
            uid = str(payload.get("user_id") or "") or (topic.user_id if topic else "")
            # 时间预算优先级：调用方显式指定 > 问卷里选的每日时间 > 默认 30
            prof = (
                s.query(LearnerProfile)
                .filter(LearnerProfile.user_id == uid, LearnerProfile.topic_id == topic_id)
                .first()
                if topic_id
                else None
            )
            minutes = int(
                payload.get("minutes") or (prof.time_budget if prof else None) or 30
            )
            budget = BUDGET.get(minutes, BUDGET[30])

            due = scheduler.due_items(
                s, user_id=uid, limit=budget["reviews"], topic_id=topic_id
            )
            # 顺手把概念名一起带上，前端好展示（避免只露 cpt_xxxx 随机串）
            due_ids = [d.concept_id for d in due]
            due_names = (
                {c.id: c.name for c in s.query(Concept).filter(Concept.id.in_(due_ids)).all()}
                if due_ids
                else {}
            )
            # 未掌握、与目标相关、按中心度排序 → 下一个该学的概念。
            # 必须限定主题：把别的主题的概念排进今天，等于替用户做决定。
            # 候选概念必须限定在当前账号名下：未选主题时也不能把别人的概念
            # 排进「今日」计划（跨账号数据泄露）。掌握度也只按本批候选回查。
            owned = select(Topic.id).where(Topic.user_id == uid) if uid else None
            cand_q = s.query(Concept).filter(Concept.goal_relevance == "must")
            if owned is not None:
                cand_q = cand_q.filter(Concept.topic_id.in_(owned))
            if topic_id:
                cand_q = cand_q.filter(Concept.topic_id == topic_id)
            candidates = (
                cand_q.order_by(Concept.centrality.desc()).limit(20).all() if uid else []
            )
            cand_ids = [c.id for c in candidates]
            lc_rows = (
                list(
                    s.query(LearnerConcept)
                    .filter(
                        LearnerConcept.concept_id.in_(cand_ids),
                        LearnerConcept.user_id == uid,
                    )
                    .all()
                )
                if cand_ids
                else []
            )
            learned = {lc.concept_id for lc in lc_rows if lc.mastery >= 0.8}
            # 自报档位一起带出去：前端据此在学习舱里标「补丁 / primer / 深讲 / 检验」，
            # 用户能看到自己选的那一档真的改变了讲法。
            state_map = {
                lc.concept_id: lc.self_state
                for lc in lc_rows
                if lc.self_state is not None
            }
            next_concepts = [
                c for c in candidates if c.id not in learned
            ][: budget["lessons"]]

            skipped = [c for c in candidates if c.id in learned]
            plan = {
                "minutes": minutes,
                "reviews": [
                    {
                        "concept_id": d.concept_id,
                        "name": due_names.get(d.concept_id, d.concept_id),
                        "due_at": d.due_at.isoformat(),
                    }
                    for d in due
                ],
                "lessons": [
                    {
                        "concept_id": c.id,
                        "name": c.name,
                        "one_line": c.one_line,
                        "self_state": state_map.get(c.id),
                    }
                    for c in next_concepts
                ],
                "outputs": budget["outputs"],
                "skipped": [{"concept_id": c.id, "name": c.name} for c in skipped],
                "topic": topic.name if topic else "",
            }
        self.log(
            f"今日计划：复习 {len(due)} · 新学 {len(next_concepts)} · 跳过 {len(skipped)}",
            topic_id=topic_id,
        )
        return {"ok": True, "plan": plan}
