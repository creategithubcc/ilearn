"""reporter —— 生成 survey / 体检报告 / 可发布 HTML。

硬规则 5：**不新增结论**。报告只组装库里已有的概念、掌握度、作答记录，
不做二次创作（早期那两节 claim 摘要已移除：日常主题里永远是空占位）。
"""

from __future__ import annotations

from typing import Any

from ..db.base import new_id
from ..db.models import (
    Artifact,
    Attempt,
    Concept,
    LearnerConcept,
    Misconception,
    Question,
    Route,
    Topic,
)
from .base import Agent


class ReporterAgent(Agent):
    name = "reporter"
    display = "报告官"
    duty = "生成报告；只基于已有数据组装，不新增结论"

    def run(self, payload: dict[str, Any]) -> dict[str, Any]:
        topic_id = payload.get("topic_id")
        kind = payload.get("type", "report")
        with self.session() as s:
            topic = s.get(Topic, topic_id) if topic_id else None
            concepts = (
                s.query(Concept).filter(Concept.topic_id == topic_id).all() if topic_id else []
            )
            concept_ids = [c.id for c in concepts]
            routes = (
                s.query(Route).filter(Route.topic_id == topic_id).all() if topic_id else []
            )
            # 学习者数据：报告不能只有领域知识，还要回答"我学得怎么样"。
            # 这三类表都带 user_id / 挂在题目下，必须按主题 owner 收口，
            # 否则一份报告会把别人的作答、误区、掌握度一起写进来。
            owner = topic.user_id if topic else ""
            lcs = (
                s.query(LearnerConcept)
                .filter(
                    LearnerConcept.concept_id.in_(concept_ids),
                    LearnerConcept.user_id == owner,
                )
                .all()
                if concept_ids
                else []
            )
            qids = [
                qid
                for (qid,) in s.query(Question.id)
                .filter(Question.topic_id == topic_id)
                .all()
            ] if topic_id else []
            attempts = (
                s.query(Attempt)
                .filter(Attempt.question_id.in_(qids), Attempt.user_id == owner)
                .order_by(Attempt.created_at.desc())
                .limit(200)
                .all()
                if qids
                else []
            )
            # 误解是「概念级」数据（建图/造题时产出，用来指导出题），并不绑定某个
            # 学习者；以前按 user_id 过滤，而这两处写入时 user_id 都是空串，
            # 结果报告永远显示「无活跃误解」。这里只按本主题的概念收口。
            miscons = (
                s.query(Misconception)
                .filter(Misconception.concept_id.in_(concept_ids))
                .limit(50)
                .all()
                if concept_ids
                else []
            )

            sections = self._assemble(topic, concepts, routes)
            sections.extend(self._assemble_learner(lcs, attempts, miscons, concepts))

            art = Artifact(
                id=new_id("art"),
                topic_id=topic_id,
                type=kind,
                title=f"{topic.name if topic else '未命名'} · 学习报告",
                sections=sections,
                source_snapshot={
                    "concept_count": len(concepts),
                    "attempt_count": len(attempts),
                },
            )
            s.add(art)
            s.commit()
            aid = art.id
        self.log(f"生成 {kind}", topic_id=topic_id, artifact_id=aid)
        return {"ok": True, "artifact_id": aid, "sections": len(sections)}

    @staticmethod
    def _assemble(topic, concepts, routes) -> list[dict[str, Any]]:
        """领域部分：只组装库里已有的概念与路线。

        以前还会摆「已支持结论 / 有争议·未支持」两节，但它们只在用户手动
        抽取 claim 后才可能有内容，日常主题里永远是空占位；claim 数据本身
        仍被建书/建概念使用，所以只删报告里的展示，不删数据链路。
        """
        rel_label = {"must": "必学", "should": "应学", "nice": "选学", "not_now": "暂缓"}
        # 路线只在早期浅层建图时落过库；现在走 deep_map 只产概念，routes 恒为空。
        # 空就别摆一节占位（还挂着"去地图页"这种已经改名的旧说法），有路线才显示。
        out: list[dict[str, Any]] = []
        if routes:
            out.append(
                {
                    "title": "学习路线",
                    "body": "\n".join(f"- {r.name}：{r.core_claim}" for r in routes),
                }
            )
        out.append(
            {
                "title": "概念清单",
                "body": "\n".join(
                    f"- {c.name}（{rel_label.get(c.goal_relevance, c.goal_relevance)}）：{c.one_line}"
                    for c in concepts[:40]
                )
                or "（暂无概念——先在学习地图里生成概念）",
            }
        )
        return out

    @staticmethod
    def _assemble_learner(lcs, attempts, miscons, concepts) -> list[dict[str, Any]]:
        """学习者画像部分：掌握度分布、练习统计、常见误解 —— 全部来自真实数据。"""
        names = {c.id: c.name for c in concepts}
        by_cid = {lc.concept_id: lc for lc in lcs}
        mastered = [lc for lc in lcs if lc.mastery >= 0.8]
        learning = [lc for lc in lcs if 0 < lc.mastery < 0.8]
        # 以前只数「有 LearnerConcept 行且 mastery=0」的概念，没做过诊断/练习的
        # 概念根本没有这一行，于是「未开始」永远是 0。这里按概念总数倒推。
        untouched_n = max(0, len(concepts) - len(mastered) - len(learning))

        scored = [a for a in attempts if a.score is not None]
        avg = (sum(a.score for a in scored) / len(scored)) if scored else None
        best = max((a.score for a in scored), default=None)
        recent = scored[:6]
        recent_lines = (
            "\n".join(
                f"- {a.created_at.strftime('%m-%d %H:%M') if a.created_at else ''} "
                f"得分 {a.score:.2f} · 等级 {a.level}"
                for a in recent
            )
            or "（还没有练习记录，去「练习」做几题）"
        )

        weak = sorted(
            ((names.get(lc.concept_id, lc.concept_id), lc) for lc in lcs
             if lc.mastery < 0.8),
            key=lambda x: x[1].mastery,
        )[:5]
        weakest_lines = (
            "\n".join(
                f"- {name}：掌握度 {lc.mastery:.2f} · "
                f"{'未开始' if lc.mastery == 0 else '学习中'}"
                for name, lc in weak
            )
            or "（都到 0.8 以上了，可以进「模拟面试」做综合检验）"
        )

        # 误解来自建图/造题阶段，是「这个主题的常见误解」，不等于用户本人错因；
        # 有内容才显示，避免再出现一节「（无活跃误解）」空占位。
        active_mis = [m for m in miscons if m.status == "active"]
        miscon_lines = "\n".join(
            f"- {names.get(m.concept_id, m.concept_id)}：{m.statement}"
            + (f"（纠正：{m.correction}）" if m.correction else "")
            for m in active_mis[:6]
        )

        out: list[dict[str, Any]] = [
            {
                "title": "学习概览",
                "body": (
                    f"- 练习 {len(scored)} 次"
                    + (f" · 平均分 {avg:.2f}" if avg is not None else "，还没有判分记录")
                    + (f" · 最高 {best:.2f}" if best is not None else "")
                    + f"\n- 共 {len(concepts)} 个概念："
                    + f"已掌握 {len(mastered)} · 学习中 {len(learning)} · 未开始 {untouched_n}"
                ),
                # 详情页据此渲染成一组统计卡片（普通文本渲染器会忽略这个键）。
                "stats": [
                    {"label": "概念总数", "value": str(len(concepts))},
                    {"label": "已掌握", "value": str(len(mastered))},
                    {"label": "学习中", "value": str(len(learning))},
                    {"label": "未开始", "value": str(untouched_n)},
                    {"label": "平均分", "value": f"{avg:.2f}" if avg is not None else "—"},
                ],
            },
            {"title": "优先补强", "body": weakest_lines},
            {"title": "最近练习", "body": recent_lines},
        ]
        if miscon_lines:
            out.append({"title": "本主题常见误解", "body": miscon_lines})
        return out

    @staticmethod
    def to_markdown(artifact: Artifact) -> str:
        lines = [f"# {artifact.title}", ""]
        for sec in artifact.sections or []:
            lines.append(f"## {sec.get('title', '')}")
            lines.append(sec.get("body", ""))
            lines.append("")
        return "\n".join(lines)
