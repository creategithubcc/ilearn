"""book —— 一份资料进库之后的一条龙编排者。

之前上传完只跑 librarian（解析完就结束），地图、题库、面试素材全靠用户手动点，
于是"资料"和"学到它会怎样"是断开的。这里的职责只有一件事：
**把六个已有零件按顺序跑完，并随时告诉外界跑到第几步了**。

六阶段：parse → extract → concepts → map → quiz → interview
每阶段都复用现有 agent，编排者不重复实现它们的逻辑。
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import select

from ..db.base import new_id
from ..db.models import Claim, Concept, Source, WorkItem
from ..llm import prompts
from .base import Agent

# (阶段名, 展示名) —— 顺序即执行顺序，前端进度条按这个渲染
PHASES: list[tuple[str, str]] = [
    ("parse", "解析文件"),
    ("extract", "抽取结论"),
    ("concepts", "归纳概念"),
    ("map", "更新地图"),
    ("quiz", "造题库"),
    ("interview", "生成面试素材"),
]
PHASE_KEYS = [p[0] for p in PHASES]
PHASE_LABEL = dict(PHASES)

CONTENT_TYPES = {"fact", "mechanism", "comparison", "procedure", "judgment", "expression"}


class BookAgent(Agent):
    name = "book"
    display = "书籍编排者"
    duty = "上传一份资料后自动串联解析→抽结论→归纳概念→更新地图→造题库→面试素材"

    def run(self, payload: dict[str, Any]) -> dict[str, Any]:
        work_id = payload.get("work_id")
        source_id = payload.get("source_id")
        topic_id = payload.get("topic_id")
        resume_from = payload.get("resume_from")
        only = payload.get("only")
        if not source_id:
            return {"ok": False, "error": "缺少 source_id"}

        with self.session() as s:
            src = s.get(Source, source_id)
            if src is None:
                return {"ok": False, "error": f"source 不存在：{source_id}"}
            topic_id = topic_id or src.topic_id
            title = src.title or src.file_path

        if not topic_id:
            return {"ok": False, "error": "这份资料没绑定主题，没法接着造地图和题库"}

        phases = [only] if (only and only in PHASE_KEYS) else list(PHASE_KEYS)
        if resume_from and resume_from in phases:
            phases = phases[phases.index(resume_from) :]
        if not phases:
            return {"ok": False, "error": f"没有可跑的阶段：{only or resume_from}"}

        total = len(phases)
        done: list[str] = []
        failed: list[str] = []
        stats: dict[str, int] = {}
        new_concepts: list[str] = []
        self._mark(work_id, source_id, topic_id, phases[0], 0, total, f"开始处理《{title}》")

        for i, phase in enumerate(phases, start=1):
            self._mark(work_id, source_id, topic_id, phase, i, total)
            try:
                res = self._dispatch(phase, source_id, topic_id, payload, new_concepts)
            except Exception as exc:  # noqa: BLE001 —— 阶段异常不能把整条管道吞掉
                self.log(f"阶段 {phase} 出错：{exc}", level="error", topic_id=topic_id)
                self._mark(work_id, source_id, topic_id, phase, i, total, f"失败：{exc}", done=done, failed=failed + [phase])
                return {
                    "ok": False,
                    "source_id": source_id,
                    "topic_id": topic_id,
                    "failed_phase": phase,
                    "error": str(exc),
                    "done_phases": done,
                }

            if not res.get("ok"):
                # 解析失败就没必要往下跑；其余阶段失败只记着，尽量把后面的跑完
                failed.append(phase)
                self.log(f"阶段 {phase} 未完成：{res.get('error', '未知原因')}", level="warn", topic_id=topic_id)
                if phase == "parse":
                    self._mark(work_id, source_id, topic_id, phase, i, total, "解析失败，已中止", done=done, failed=failed)
                    return {"ok": False, "source_id": source_id, "topic_id": topic_id,
                            "failed_phase": phase, "error": res.get("error", "解析失败"), "done_phases": done}
            else:
                done.append(phase)

            self._collect_stats(phase, res, stats, new_concepts)
            self._mark(work_id, source_id, topic_id, phase, i, total, "完成",
                       done=done, failed=failed, stats=stats)

        stats["passages"] = self._count_passages(source_id)
        stats["claims"] = self._count_claims(source_id, topic_id)

        self._mark(work_id, source_id, topic_id, None, total, total, "处理完成", done=done, failed=failed)
        self.log(
            f"《{title}》处理完成：{stats.get('claims', 0)} 条结论 / {stats.get('concepts', 0)} 个新概念",
            topic_id=topic_id,
            **stats,
        )
        return {
            "ok": not failed,
            "source_id": source_id,
            "topic_id": topic_id,
            "done_phases": done,
            "failed_phases": failed,
            "stats": stats,
        }

    # ---------------------------------------------------------------- 分发

    def _dispatch(self, phase, source_id, topic_id, payload, new_concepts) -> dict:
        from .registry import get_agent

        if phase == "parse":
            return get_agent("librarian", self.ctx).run({"source_id": source_id})
        if phase == "extract":
            # 几千字的资料段落也就十几个，全部跑完；默认 limit=5 是旧版留下的、不够用的值
            extractor = get_agent("extractor", self.ctx)
            res = extractor.run({"source_id": source_id, "limit": 500})
            # 模型偶尔返回空：再试一次；仍为 0 就如实报失败，别让后面阶段在空结论上瞎跑
            if res.get("ok") and not res.get("claims"):
                res = extractor.run({"source_id": source_id, "limit": 500})
            if res.get("ok") and not res.get("claims"):
                return {"ok": False, "error": "模型没抽到结论，可单独重跑这一阶段"}
            return res
        if phase == "concepts":
            return self._induce_concepts(source_id, topic_id)
        if phase == "map":
            # force 默认 False：已有地图就复用（新概念已经落在 Concept 表里，接口会读出来）
            return get_agent("cartographer", self.ctx).run(
                {"topic_id": topic_id, "force": bool(payload.get("force"))}
            )
        if phase == "quiz":
            ids = new_concepts or None
            return get_agent("examiner", self.ctx).run(
                {
                    "action": "bank",
                    "topic_id": topic_id,
                    "concept_ids": ids,
                    "per_concept": int(payload.get("per_concept", 3) or 3),
                    "limit_concepts": len(ids or []) or 20,
                    "concurrency": max(1, int(payload.get("concurrency", 4) or 4)),
                }
            )
        if phase == "interview":
            return self._interview_material(topic_id, new_concepts, payload)
        return {"ok": False, "error": f"未知阶段：{phase}"}

    # ---------------------------------------------------------------- 阶段实现

    def _induce_concepts(self, source_id: str, topic_id: str, max_concepts: int = 14) -> dict:
        """把这本书抽出的结论归纳成概念清单（增量去重，重跑不会重复造概念）。"""
        llm = self.require_llm()
        with self.session() as s:
            src = s.get(Source, source_id)
            title = (src.title if src else "") or source_id
            # 先在 SQL 里只取轻量列，再按来源过滤 —— 之前先 limit(500) 再过滤，
            # 主题里有多本书时，目标书的结论可能根本不在这 500 条里，
            # 于是误报「这本书没抽到结论」。
            claims = [
                c
                for c in s.scalars(
                    select(Claim)
                    .where(Claim.topic_id == topic_id)
                    .order_by(Claim.created_at.desc())
                ).all()
                if source_id in (c.source_ids or [])
            ]
            if not claims:
                return {"ok": False, "error": "这本书还没抽到结论，先跑抽取阶段"}

            existing = [
                c.name
                for c in s.scalars(select(Concept).where(Concept.topic_id == topic_id).limit(300)).all()
            ]
            text = "\n".join(f"- {c.text}" for c in claims[:60])
            prompt = prompts.build(
                "P11_book_concepts",
                json_mode=True,
                title=title,
                claims=text,
                existing="、".join(existing[:80]) or "（暂无）",
            )
        # 模型请求在事务外：一次 complete_json 可能几十秒，不能一直占着写锁
        data = llm.complete_json(prompt, default=None)
        items = data.get("concepts") if isinstance(data, dict) else data
        if not items:
            return {"ok": False, "error": "模型没返回概念清单"}

        seen = set(existing)
        created: list[str] = []
        with self.session() as s:
            for it in list(items)[:max_concepts]:
                if not isinstance(it, dict):
                    continue
                name = (it.get("name") or "").strip()
                if not name or name in seen:
                    continue
                seen.add(name)
                ctype = (it.get("content_type") or "fact").strip()
                if ctype not in CONTENT_TYPES:
                    ctype = "fact"
                try:
                    centrality = float(it.get("centrality", 0.5) or 0.5)
                except (TypeError, ValueError):
                    centrality = 0.5
                c = Concept(
                    id=new_id("cpt"),
                    topic_id=topic_id,
                    name=name,
                    one_line=(it.get("one_line") or "").strip(),
                    why_it_matters=(it.get("why_it_matters") or "").strip(),
                    content_type=ctype,
                    centrality=max(0.1, min(1.0, centrality)),
                    layer=int(it.get("layer", 1) or 1),
                    goal_relevance="must",
                    verification_question=(it.get("verification_question") or "").strip(),
                )
                s.add(c)
                s.flush()
                created.append(c.id)
            s.commit()

        self.log(f"从《{title}》归纳出 {len(created)} 个概念", topic_id=topic_id, concepts=len(created))
        return {"ok": bool(created), "concepts": len(created), "concept_ids": created,
                "error": "" if created else "没归纳出新概念"}

    def _interview_material(self, topic_id: str, new_concepts: list[str], payload: dict) -> dict:
        """按这本书的概念生成几道面试素材题（context=interview，供面试页调用）。"""
        from .registry import get_agent

        examiner = get_agent("examiner", self.ctx)
        n = max(1, min(6, int(payload.get("interview_questions", 3) or 3)))
        created = 0
        for cid in (new_concepts or [])[:n]:
            res = examiner.run({"concept_id": cid, "topic_id": topic_id, "context": "interview"})
            if res.get("ok"):
                created += 1
        self.log(f"生成 {created} 道面试题素材", topic_id=topic_id, questions=created)
        return {"ok": created > 0, "questions": created, "error": "" if created else "没生成面试题"}

    # ---------------------------------------------------------------- 进度与统计

    def _mark(self, work_id, source_id, topic_id, phase, index, total, note="", done=None, failed=None, stats=None):
        """把当前阶段写回 WorkItem.payload（前端靠它画进度条），同时落一条 Event。"""
        if phase:
            label = PHASE_LABEL.get(phase, phase)
            self.log(f"[{index}/{total}] {label}{('：' + note) if note else ''}", topic_id=topic_id)
        if not work_id:
            return
        with self.session() as s:
            item = s.get(WorkItem, work_id)
            if item is None:
                return
            p = dict(item.payload or {})
            p.update({
                "source_id": source_id,
                "topic_id": topic_id,
                "phase": phase,
                "phase_label": PHASE_LABEL.get(phase, phase) if phase else "完成",
                "phase_index": index,
                "phase_total": total,
                "phase_note": note,
                "done_phases": done if done is not None else p.get("done_phases", []),
                "failed_phases": failed if failed is not None else p.get("failed_phases", []),
                "stats": stats if stats is not None else p.get("stats", {}),
            })
            item.payload = p
            s.commit()

    def _collect_stats(self, phase, res, stats, new_concepts) -> None:
        if phase == "extract":
            stats["claims"] = int(res.get("claims", stats.get("claims", 0)) or 0)
        elif phase == "concepts":
            ids = res.get("concept_ids") or []
            stats["concepts"] = int(res.get("concepts", len(ids)) or 0)
            new_concepts.extend(ids)
        elif phase == "quiz":
            stats["questions"] = int(res.get("generated", stats.get("questions", 0)) or 0)
        elif phase == "interview":
            stats["interview"] = int(res.get("questions", 0) or 0)

    def _count_passages(self, source_id: str) -> int:
        from ..db.models import Passage

        with self.session() as s:
            return len(s.scalars(select(Passage.id).where(Passage.source_id == source_id).limit(2000)).all())

    def _count_claims(self, source_id: str, topic_id: str) -> int:
        with self.session() as s:
            return len(
                [
                    c
                    for c in s.scalars(select(Claim).where(Claim.topic_id == topic_id).limit(1000)).all()
                    if source_id in (c.source_ids or [])
                ]
            )


__all__ = ["BookAgent", "PHASES", "PHASE_KEYS", "PHASE_LABEL"]
