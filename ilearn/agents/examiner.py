"""examiner —— 出题、判分、更新掌握度。

硬规则：**不讲解**。一讲解就会往对的方向找补，评估失真（文档 4.2）。
判完只给结构化反馈：对的 / 漏的 / 错的 + 一个追问，讲解交给 tutor。
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import select

from ..db.base import new_id, utcnow
from ..db.models import Attempt, Concept, LearnerConcept, Question, ReviewItem, Source, Topic
from ..engine import scheduler
from ..retrieval import hybrid
from . import quiz
from .base import Agent


def build_citations(s, query: str, topic_id: str | None, limit: int = 3) -> list[dict]:
    """给一道题回填原文出处（Question.citations）。

    这个字段以前从来没被写过 —— 题和"它出自资料哪一段"是断开的。
    按题干检索资料库，把命中的段落挂上去，结构与 tutor 的 claims 对齐，
    这样 hybrid.verify_claims 之类的校验器能直接吃。
    """
    if not query:
        return []
    if topic_id:
        # 没上传过资料的主题做全文检索纯属浪费：FTS 对中文题干很慢，
        # 批量造题时每道题都搜一遍能把收尾拖成几十秒，且注定搜不到。
        has_source = s.scalar(
            select(Source.id).where(Source.topic_id == topic_id).limit(1)
        )
        if has_source is None:
            return []
    try:
        hits = hybrid.search(s, query, topic_id=topic_id, limit=limit)
    except Exception:  # noqa: BLE001 —— 检索挂了也不能阻止出题
        return []
    if not hits:
        return []
    ids = {h.get("source_id") for h in hits if h.get("source_id")}
    titles = {}
    if ids:
        for src in s.scalars(select(Source).where(Source.id.in_(list(ids)))).all():
            titles[src.id] = src.title or ""
    return [
        {
            "passage_id": h.get("passage_id"),
            "source_id": h.get("source_id"),
            "locator": h.get("locator") or "",
            "title": titles.get(h.get("source_id"), ""),
            "quote": (h.get("text") or "")[:200],
            "score": h.get("score"),
        }
        for h in hits
    ]

# 掌握度更新的证据权重（文档 6.4）
EVIDENCE_WEIGHT = {
    "mcq": 0.5,
    "cloze": 0.5,
    "judge": 0.8,
    "open": 1.0,
    "spot_error": 1.0,
    "case": 1.2,
    "teachback": 1.2,
}

ALPHA = 0.3


class ExaminerAgent(Agent):
    name = "examiner"
    display = "考官"
    duty = "出题、判分、更新掌握度；不讲解"

    def run(self, payload: dict[str, Any]) -> dict[str, Any]:
        action = payload.get("action")
        if action == "grade":
            return self.grade(payload)
        if action == "bank":
            return self.build_bank(payload)
        return self.generate(payload)

    def build_bank(self, payload: dict[str, Any]) -> dict[str, Any]:
        """批量造题库（后台任务走这里）。"""
        from . import bank

        return bank.build_bank(
            self,
            payload.get("topic_id"),
            per_concept=int(payload.get("per_concept", 4) or 4),
            concurrency=int(payload.get("concurrency", 4) or 4),
            limit_concepts=int(payload.get("limit_concepts", 60) or 60),
            types=payload.get("types") or None,
            concept_ids=payload.get("concept_ids") or None,
            work_id=payload.get("work_id") or "",
        )

    # ---------------- 出题 ----------------

    def generate(self, payload: dict[str, Any]) -> dict[str, Any]:
        concept_id = payload.get("concept_id")
        topic_id = payload.get("topic_id")
        qtype = payload.get("type")
        # 题型是用户可控字段，会原样落库、再回到前端渲染。只接受白名单里的值，
        # 其余（包括带 HTML 的字符串）一律当作「没指定」，由 pick_type 重新挑。
        if qtype not in quiz.QUESTION_TYPES:
            qtype = None

        with self.session() as s:
            concept = s.get(Concept, concept_id) if concept_id else None
            if concept is None:
                # 没给概念就从主题里挑一个最该考的：中心度高、掌握度低
                concept = self._pick_concept(s, topic_id)
            if concept is None:
                return {"ok": False, "error": "没有可考的概念，先生成地图或建概念"}

            lc = self._learner_concept(s, concept.id)
            qtype = qtype or quiz.pick_type(concept.content_type, lc.mastery, lc.seen_types)
            mastery = lc.mastery
            misconceptions = self._known_misconceptions(s, concept.id)
            topic_for_q = topic_id or concept.topic_id
            s.commit()  # 先提交学习者记录，别让下面几十秒的模型请求占着写事务

        # LLM 调用在事务外：SQLite 同时只允许一个写事务，把模型请求包在
        # session 里会让前台其它写接口等锁失败（database is locked → 500）。
        llm = self.ctx.llm
        fields = quiz.build_question(
            llm, concept, qtype, mastery=mastery, misconceptions=misconceptions
        )
        # 兜底题会把单选换成复述题，题型必须跟着改
        qtype = quiz.question_type_of(fields, qtype)

        with self.session() as s:
            q = Question(
                id=new_id("qst"),
                topic_id=topic_for_q,
                context=payload.get("context", "practice"),
                type=qtype,
                stem=fields["stem"],
                options=fields["options"],
                answer_key=fields["answer_key"],
                misconception_targets=fields["misconception_targets"],
                concept_ids=[concept.id],
                difficulty=float(payload.get("difficulty", 0.5)),
                citations=build_citations(s, fields["stem"] or concept.name, topic_for_q),
            )
            s.add(q)
            s.flush()
            self._write_rubric(s, q, fields["criteria"], qtype)
            s.commit()
            out = self._question_payload(q, concept)

        self.log(
            f"出题 {qtype}（{fields.get('generated_by')}）",
            topic_id=topic_id,
            question_id=out["id"],
        )
        return {"ok": True, **out}

    @staticmethod
    def _pick_concept(s, topic_id):
        # 无归属主题时绝不全局挑选：否则会把题写进别人的主题并读回其私密资料
        # 片段（跨租户 IDOR）。出题必须锚定在某个具体主题上。
        if not topic_id:
            return None
        stmt = select(Concept).order_by(Concept.centrality.desc())
        stmt = stmt.where(Concept.topic_id == topic_id)
        # 归属者从主题反推（后台无请求上下文），只统计这个人的掌握度，
        # 否则会把别人的练习情况混进来影响选题
        from ..db.models import Topic

        topic = s.get(Topic, topic_id)
        uid = topic.user_id if topic else ""
        stmt_lc = select(LearnerConcept)
        if uid:
            stmt_lc = stmt_lc.where(LearnerConcept.user_id == uid)
        lcs = {lc.concept_id: lc for lc in s.scalars(stmt_lc).all()}
        candidates = list(s.scalars(stmt.limit(30)).all())
        if not candidates:
            return None
        # 与目标无关的不考；掌握度低的优先
        must = [c for c in candidates if c.goal_relevance != "not_now"] or candidates
        return min(must, key=lambda c: lcs.get(c.id).mastery if c.id in lcs else 0.0)

    @staticmethod
    def _learner_concept(s, concept_id: str) -> LearnerConcept:
        """取（或建）这条概念的掌握度记录。

        后台线程里没有请求上下文，拿不到"当前登录账号"，所以归属者要从
        概念所属主题反推 —— 主题带了 user_id，这就是隔离的锚点。
        """
        from ..db.models import Topic

        uid = ""
        concept = s.get(Concept, concept_id)
        if concept is not None and concept.topic_id:
            topic = s.get(Topic, concept.topic_id)
            uid = topic.user_id if topic else ""
        lc = s.scalar(
            select(LearnerConcept).where(
                LearnerConcept.concept_id == concept_id, LearnerConcept.user_id == uid
            )
        )
        if lc is None:
            lc = LearnerConcept(id=new_id("lcp"), concept_id=concept_id, user_id=uid)
            s.add(lc)
            s.flush()
        return lc

    @staticmethod
    def _known_misconceptions(s, concept_id: str) -> list[str]:
        from ..db.models import Misconception

        rows = s.scalars(
            select(Misconception).where(
                Misconception.concept_id == concept_id,
                # 状态实际取值是 active / resolved（stats.py 同口径）；
                # 历史数据里可能还有 fixed，一并当作已解决排除。
                Misconception.status.notin_(("resolved", "fixed")),
            )
        ).all()
        return [m.statement for m in rows if m.statement][:5]

    @staticmethod
    def _write_rubric(s, q: Question, criteria: list, qtype: str) -> None:
        """判据独立成表（文档 6.4）：客观题用 checklist，主观题用 dimensional。"""
        from ..db.models import Rubric, RubricCriterion

        if not criteria:
            return
        rub = Rubric(
            id=new_id("rbr"),
            question_id=q.id,
            mode=(
                "checklist"
                if quiz.TYPE_META.get(qtype, {}).get("local")
                else "dimensional"
            ),
        )
        s.add(rub)
        s.flush()
        for i, c in enumerate(criteria[:8]):
            if isinstance(c, dict):
                text, required = c.get("text", ""), bool(c.get("required"))
            else:
                text, required = str(c), False
            if not text:
                continue
            s.add(
                RubricCriterion(
                    id=new_id("rbc"),
                    rubric_id=rub.id,
                    text=text,
                    required=1 if required else 0,
                    order=i,
                )
            )

    @staticmethod
    def _criteria_for(s, q: Question) -> list[dict]:
        from ..db.models import Rubric

        rub = s.scalar(select(Rubric).where(Rubric.question_id == q.id))
        if rub is None:
            return []
        return [
            {"id": c.id, "text": c.text, "required": bool(c.required)}
            for c in sorted(rub.criteria, key=lambda x: x.order)
        ]

    @staticmethod
    def _question_payload(q: Question, concept: Concept | None = None) -> dict[str, Any]:
        return {
            "id": q.id,
            "type": q.type,
            "type_label": quiz.TYPE_META.get(q.type, {}).get("label", q.type),
            "context": q.context,
            "stem": q.stem,
            "options": q.options or [],
            "concept_ids": q.concept_ids or [],
            "concept_name": concept.name if concept else "",
            "difficulty": q.difficulty,
            "citations": q.citations or [],
        }

    # ---------------- 判分 ----------------

    def grade(self, payload: dict[str, Any]) -> dict[str, Any]:
        question_id = payload.get("question_id")
        answer = payload.get("answer", "")
        confidence = float(payload.get("confidence", 0.5))
        if not question_id:
            return {"ok": False, "error": "缺少 question_id"}

        with self.session() as s:
            q = s.get(Question, question_id)
            if q is None:
                return {"ok": False, "error": f"question 不存在：{question_id}"}

            res = quiz.grade(self.ctx.llm, q, answer, self._criteria_for(s, q))
            score = float(res.get("score", 0.0))
            # 归属从题目所属主题反推：Agent 也可能在后台线程里跑，拿不到 g.uid
            topic = s.get(Topic, q.topic_id) if q.topic_id else None
            attempt = Attempt(
                id=new_id("atp"),
                question_id=question_id,
                user_id=(topic.user_id or "") if topic else "",
                answer=answer,
                normalized_answer=answer.strip().lower(),
                confidence=confidence,
                hints_used=int(payload.get("hints_used", 0)),
                time_spent=int(payload.get("time_spent", 0)),
                score=score,
                level=quiz.level_of(score),
                matched_criteria=res.get("matched") or [],
                missed_criteria=res.get("missed") or [],
                wrong_criteria=res.get("wrong") or [],
                detected_misconceptions=res.get("misconceptions") or [],
                feedback=res.get("feedback") or "",
                graded_by=res.get("graded_by", "examiner"),
                critic_status="pending",
            )
            s.add(attempt)
            s.flush()

            changes = self.apply_result(s, q, score, confidence, attempt.graded_by)
            s.commit()
            aid = attempt.id

        self.log(
            f"判分 {score:.2f}（{attempt.graded_by}）",
            topic_id=q.topic_id,
            attempt_id=aid,
        )
        return {
            "ok": True,
            "attempt_id": aid,
            "score": score,
            "level": attempt.level,
            "graded_by": attempt.graded_by,
            "matched": attempt.matched_criteria,
            "missed": attempt.missed_criteria,
            "wrong": attempt.wrong_criteria,
            "misconceptions": attempt.detected_misconceptions,
            "feedback": attempt.feedback,
            "mastery": changes,
        }

    # ---------------- 写回学习者图 ----------------

    def apply_result(
        self,
        s,
        q: Question,
        score: float,
        confidence: float = 0.5,
        graded_by: str = "examiner",
    ) -> dict[str, dict[str, float]]:
        """把一次作答写进学习者图：掌握度 + 信心校准 + 复习队列。"""
        # 粗判的证据不可靠，权重打到 25%，别让它把掌握度带跑偏
        factor = 0.25 if graded_by == "local-fallback" else 1.0
        changes: dict[str, dict[str, float]] = {}
        for cid in q.concept_ids or []:
            lc = self._learner_concept(s, cid)
            before = lc.mastery
            lc.mastery = self.update_mastery(lc, score, q.type, factor)
            # 信心与得分的差就是校准度：总说"很有把握"却答错 → 负数
            lc.confidence = round(0.7 * (lc.confidence or 0.0) + 0.3 * confidence, 4)
            lc.calibration = round(lc.confidence - score, 4)
            lc.last_review = utcnow()
            lc.source = "verified"
            if lc.mastery >= 0.9:
                lc.verified = 1

            seen = set(lc.seen_types or [])
            seen.add(q.type)
            lc.seen_types = sorted(seen)

            # lc 已经是按本人取到（或新建）的记录，直接沿用它的归属，避免再查一次主题
            ri = s.scalar(
                select(ReviewItem).where(
                    ReviewItem.concept_id == cid,
                    ReviewItem.user_id == lc.user_id,
                    ReviewItem.state == "active",
                )
            )
            if ri is None:
                ri = ReviewItem(
                    id=new_id("rvi"),
                    user_id=lc.user_id,
                    concept_id=cid,
                    state="active",
                )
                s.add(ri)
                s.flush()
            ri.question_id = q.id
            ri.last_type = q.type
            scheduler.schedule_next(ri, score)
            lc.next_review = ri.due_at
            lc.interval_days = ri.interval_days
            lc.ease = ri.ease
            lc.lapses = ri.lapses

            changes[cid] = {
                "before": round(before, 3),
                "after": round(lc.mastery, 3),
                "next_review_in_days": round(ri.interval_days, 3),
            }
        return changes

    @staticmethod
    def update_mastery(lc, score: float, qtype: str, factor: float = 1.0) -> float:
        """mastery += α * w * factor * (score - mastery)；同类型重复考，α 打折。"""
        w = EVIDENCE_WEIGHT.get(qtype, 1.0) * factor
        alpha = ALPHA
        if qtype in (lc.seen_types or []):
            alpha *= 0.6  # 同一种题型反复答对，信息量递减
        new = lc.mastery + alpha * w * (score - lc.mastery)
        return max(0.0, min(1.0, new))
