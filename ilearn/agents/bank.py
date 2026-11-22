"""题库工厂：一次调用榨出一套题，并发跑满所有概念。

三条原则：

1. **一次调用出一批**（不是一题一调）—— 一个概念的全套题型 + 常见误解一次问出来，
   省往返，也让模型在同一上下文里保持题目之间不雷同。
2. **要过门禁才入库** —— 凑数选项、答案不在选项里、判据只有一条的题全部丢掉。
   假题进了库，就会拿假数据去更新掌握度，比没有题更糟。
3. **断点续跑** —— 已够题数的概念直接跳过，重跑只会补缺口。

没有连接 LLM 时这里一道题都不出（不像单题出题还有兜底）：
批量造一堆"用自己的话讲"的同质题没有意义。
"""

from __future__ import annotations

import contextvars
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any

from sqlalchemy import select

from ..db.base import new_id
from ..db.models import Concept, Misconception, Question, Rubric, RubricCriterion
from ..llm import prompts
from . import quiz
from .examiner import build_citations

# 一次调用最多要几道题：再多模型就开始偷懒（选项变短、判据变水）
MAX_PER_CALL = 6
DEFAULT_TEMPERATURE = 0.5  # 批量出题要多样性，但不能飘到编造


def type_plan(content_type: str, want: int) -> list[str]:
    """按内容类型排出题型序列。

    单选最耐用（也最好判），允许多道；主观题每种只出一道，
    否则一个概念底下会堆五道长得一样的简答。
    """
    pool = quiz.TYPE_BY_CONTENT.get(content_type or "") or ["mcq", "open"]
    seq: list[str] = []
    i = 0
    while len(seq) < max(1, min(want, MAX_PER_CALL)) and i < 60:
        t = pool[i % len(pool)]
        if t == "mcq" or seq.count(t) == 0:
            seq.append(t)
        i += 1
    return seq


def plan_need(planned: list[str], have: dict[str, int]) -> list[str]:
    """扣掉已经有的，只补缺口 —— 重跑不会重复造题。"""
    need = Counter(planned)
    left = need.copy()
    todo: list[str] = []
    for t in planned:
        if left[t] > 0 and have.get(t, 0) < need[t]:
            todo.append(t)
            left[t] -= 1
    # 已有 N 道就少补 N 道
    out: list[str] = []
    used = Counter()
    for t in todo:
        if have.get(t, 0) + used[t] < need[t]:
            out.append(t)
            used[t] += 1
    return out


def _spec(types: list[str]) -> str:
    counts = Counter(types)
    labels = [f"{quiz.TYPE_META.get(t, {}).get('label', t)}×{n}" for t, n in counts.items()]
    return "、".join(labels) + f"（共 {len(types)} 道，type 字段用：{', '.join(counts)}）"


def generate_for_concept(
    llm,
    concept: dict[str, Any],
    types: list[str],
    known: list[str] | None = None,
    temperature: float = DEFAULT_TEMPERATURE,
) -> tuple[list[dict], list[dict], list[str]]:
    """为一个概念生成一批题。返回 (合格题, 新误解, 丢弃原因)。"""
    data = llm.complete_json(
        prompts.build(
            "P17_bank_batch",
            concept=concept["name"],
            one_line=concept.get("one_line") or "",
            content_type=concept.get("content_type") or "fact",
            why=concept.get("why") or "",
            misconceptions="；".join(known or []) or "（暂无记录）",
            types=_spec(types),
            json_mode=True,
        ),
        default=None,
        temperature=temperature,
    )
    if not isinstance(data, dict):
        return [], [], ["模型没有返回可解析的 JSON"]

    accepted: list[dict] = []
    rejected: list[str] = []
    # 计划外但合法的题也留下：模型已经吐出来的好题不该扔，这才是"榨干"。
    # 只挡两类：跟这个概念的内容类型不搭的（拿单选考流程），以及同题型堆太多的。
    legal = set(quiz.TYPE_BY_CONTENT.get(concept.get("content_type") or "", [])) | set(types)
    cap = {t: max(2, Counter(types)[t]) for t in legal}

    for raw in (data.get("questions") or [])[: MAX_PER_CALL + 4]:
        if not isinstance(raw, dict):
            continue
        qtype = str(raw.get("type") or "").strip() or (types[0] if types else "mcq")
        if qtype not in quiz.TYPE_META:
            rejected.append(f"未知题型 {qtype}")
            continue
        if qtype not in legal:
            rejected.append(f"{qtype} 与这个概念的内容类型不匹配")
            continue
        if cap.get(qtype, 0) <= 0:
            rejected.append(f"{quiz.TYPE_META[qtype]['label']}已经够了")
            continue

        item = quiz.normalize_item(raw, qtype)
        reason = quiz.validate_item(qtype, item)
        if reason:
            rejected.append(f"{quiz.TYPE_META[qtype]['label']}：{reason}")
            continue

        cap[qtype] -= 1
        item["type"] = qtype
        item["concept_id"] = concept["id"]
        accepted.append(item)

    miscon: list[dict] = []
    seen = {str(k or "").strip() for k in (known or [])}
    for m in (data.get("misconceptions") or [])[:5]:
        if not isinstance(m, dict):
            continue
        stmt = str(m.get("statement") or "").strip()
        if len(stmt) < 4 or stmt in seen:
            continue
        seen.add(stmt)
        miscon.append({"statement": stmt, "correction": str(m.get("correction") or "").strip()})

    return accepted, miscon, rejected


def build_bank(
    agent,
    topic_id: str,
    *,
    per_concept: int = 4,
    concurrency: int = 4,
    limit_concepts: int = 60,
    types: list[str] | None = None,
    temperature: float = DEFAULT_TEMPERATURE,
    concept_ids: list[str] | None = None,
    work_id: str = "",
) -> dict[str, Any]:
    """给一个主题批量造题库。概念之间并发调 LLM，落库在主线程串行做。

    传 concept_ids 就只给这几个概念造（子页面「只给这个概念生成题库」用），
    不传就按中心度取前 limit_concepts 个。
    """
    llm = agent.llm
    if llm is None or getattr(llm, "name", "") != "openai":
        return {
            "ok": False,
            "error": "当前不是真实 LLM（provider=echo）。"
            "先在设置里填 base_url / api_key / model，点「测试连接」通过后再来造题库",
        }

    # ① 只读一次库，把需要的东西取成普通 dict（session 关了还能用）
    with agent.session() as s:
        stmt = select(Concept).where(Concept.topic_id == topic_id)
        if concept_ids:
            stmt = stmt.where(Concept.id.in_(list(concept_ids)))
        else:
            stmt = (
                stmt.order_by(Concept.centrality.desc(), Concept.layer.asc())
                .limit(limit_concepts)
            )
        rows = s.scalars(stmt).all()
        concepts = [
            {
                "id": c.id,
                "name": c.name,
                "one_line": c.one_line,
                "content_type": c.content_type,
                "why": c.why_it_matters,
            }
            for c in rows
        ]
        # 已有题数（按概念 × 题型）
        have: dict[str, dict[str, int]] = {}
        for q in s.scalars(select(Question).where(Question.topic_id == topic_id)).all():
            for cid in q.concept_ids or []:
                have.setdefault(cid, Counter())[q.type] += 1
        existing_stems = {quiz.stem_key(q.stem) for q in s.scalars(select(Question)).all()}
        known_mis: dict[str, list[str]] = {}
        for m in s.scalars(select(Misconception)).all():
            if m.concept_id:
                known_mis.setdefault(m.concept_id, []).append(m.statement)

    def _progress(done: int, total: int, note: str = "") -> None:
        """把进度写回 work_item（/api/jobs 画进度条）。失败不影响造题。"""
        if not work_id:
            return
        try:
            from ..db import new_session
            from ..engine import cas

            with new_session() as ps:
                cas.set_progress(ps, work_id, done, total, note)
        except Exception:  # noqa: BLE001 - 进度只是装饰
            pass

    if not concepts:
        return {"ok": False, "error": "这个主题还没有概念，先生成地图或手工建概念"}

    # ② 计划：谁还需要出题
    jobs: list[tuple[dict, list[str]]] = []
    skipped = 0
    for c in concepts:
        planned = list(types) if types else type_plan(c.get("content_type") or "", per_concept)
        todo = plan_need(planned, have.get(c["id"], {}))
        if not todo:
            skipped += 1
            continue
        jobs.append((c, todo))

    if not jobs:
        return {
            "ok": True,
            "topic_id": topic_id,
            "generated": 0,
            "skipped_concepts": skipped,
            "reason": "每个概念的题都够了（要加量就调 per_concept）",
        }

    _progress(0, len(jobs), "开始出题")
    agent.log(
        f"开始造题库：{len(jobs)} 个概念 · 并发 {concurrency} · 每概念 {per_concept} 题",
        topic_id=topic_id,
    )

    # ③ 并发调 LLM（这一步不碰数据库）
    results: list[tuple[dict, list[dict], list[dict], list[str]]] = []
    errors: list[str] = []
    with ThreadPoolExecutor(max_workers=max(1, min(concurrency, 8))) as pool:
        futures = {
            # 子线程默认不带当前 ContextVar：不显式复制，LLM 账本里的
            # user_id / kind 全是空，配额与成本归属都算不到人头上。
            pool.submit(
                contextvars.copy_context().run,
                generate_for_concept,
                llm,
                c,
                todo,
                known_mis.get(c["id"], [])[:5],
                temperature,
            ): c
            for c, todo in jobs
        }
        for fut in as_completed(futures):
            c = futures[fut]
            try:
                items, miscon, rejected = fut.result()
            except Exception as exc:  # noqa: BLE001 - 单个概念失败不能拖垮整批
                errors.append(f"{c['name']}：{type(exc).__name__} {exc}"[:200])
                continue
            results.append((c, items, miscon, rejected))
            _progress(len(results) + len(errors), len(jobs), f"已出 {len(results)}/{len(jobs)} 个概念")

    # 主轮结束后先算补漏名单：进度总数从一开始就用最终值，
    # 免得收尾阶段从 10/10 回退成 10/12。
    gaps: list[tuple[dict, list[str]]] = []
    if not types:
        # 只救「一道题都没出」的概念。原来看 coverage 的默认 4 题型，
        # per_concept=3 的批量也永远「缺类型」，于是每个概念都要再补一轮，
        # 整体耗时直接翻倍（还经常卡在一条慢调用上）。现在正常产出就收工。
        got = {c["id"]: len(items) for c, items, _m, _r in results}
        for c, todo in jobs:
            if not got.get(c["id"]) and todo:
                gaps.append((c, todo[:2]))
    total_all = len(jobs) + len(gaps)
    # 落库/收尾期间不要把进度画成 100%：留一格，等真正结束再交给 finish_work。
    _progress(min(len(jobs), max(0, total_all - 1)), total_all, "入库中")

    # ④ 落库（串行）：题 + rubric + 误解，去重后写
    #
    # 注意：落库事务会一直持有 SQLite 写锁，直到 s.commit()。这期间绝不能
    # 调 agent.log()/bus.publish() —— publish 会另开一个 session 写 event 表，
    # 拿不到写锁就按 busy_timeout 干等 30 秒再失败。一个概念一条日志，
    # 10 个概念就能把「已 10/10」的收尾拖成好几分钟。日志先攒着，提交后再发。
    generated = 0
    rejected_total = 0
    miscon_total = 0
    by_type: Counter = Counter()
    pending_logs: list[tuple[str, str]] = []
    with agent.session() as s:
        for c, items, miscon, rejected in results:
            rejected_total += len(rejected)
            added, dup = _persist(s, topic_id, items, existing_stems, by_type)
            generated += added
            rejected_total += dup
            for m in miscon:
                dup_m = s.scalar(
                    select(Misconception).where(
                        Misconception.concept_id == c["id"],
                        Misconception.statement == m["statement"],
                    )
                )
                if dup_m is None:
                    s.add(
                        Misconception(
                            id=new_id("msc"),
                            concept_id=c["id"],
                            statement=m["statement"],
                            correction=m["correction"],
                            detected_by="cartographer",
                            status="active",
                        )
                    )
                    miscon_total += 1
            s.flush()

            if items or rejected:
                pending_logs.append((
                    f"{c['name']}：入库 {len(items)} 题"
                    + (f" · 丢弃 {len(rejected)}" if rejected else "")
                    + (f" · 误解 {len(miscon)}" if miscon else ""),
                    "warn" if not items else "info",
                ))
        s.commit()
    for msg, level in pending_logs:
        agent.log(msg, topic_id=topic_id, level=level)

    # ⑤ 补漏：第一轮没凑齐的题型，用单题模板再要一轮（有上限，别无脑烧钱）
    filled = 0
    if gaps:
        _progress(len(jobs), total_all, f"补漏：{len(gaps)} 个概念缺题型")
        agent.log(
            f"补漏：{len(gaps)} 个概念还缺题型，用单题模板再要一轮",
            topic_id=topic_id,
        )
        patch: list[tuple[dict, list[dict], list[str]]] = []
        with ThreadPoolExecutor(max_workers=max(1, min(concurrency, 8))) as pool:
            # 补漏同样是并发调模型：不复制上下文，这一批的账本又会丢归属
            futs = {
                pool.submit(contextvars.copy_context().run, fill_gaps, llm, c, ts): c
                for c, ts in gaps
            }
            for fut in as_completed(futs):
                c = futs[fut]
                try:
                    items, rej = fut.result()
                except Exception as exc:  # noqa: BLE001
                    errors.append(f"补漏 {c['name']}：{type(exc).__name__} {exc}"[:200])
                    continue
                patch.append((c, items, rej))
                _progress(len(jobs) + len(patch), total_all, f"补漏 {c['name']}")
        pending_logs = []
        with agent.session() as s:
            for c, items, rej in patch:
                rejected_total += len(rej)
                added, dup = _persist(s, topic_id, items, existing_stems, by_type)
                generated += added
                rejected_total += dup
                filled += added
                if added:
                    pending_logs.append(f"补漏 {c['name']}：+{added} 题")
            s.commit()
        for msg in pending_logs:
            agent.log(msg, topic_id=topic_id)
        if filled:
            agent.log(f"补漏入库 {filled} 题", topic_id=topic_id)

    _progress(total_all, total_all, "完成")
    stats = {
        "ok": True,
        "filled": filled if not types else 0,
        "topic_id": topic_id,
        "concepts": len(jobs),
        "skipped_concepts": skipped,
        "generated": generated,
        "rejected": rejected_total,
        "misconceptions": miscon_total,
        "by_type": dict(by_type),
        "errors": errors[:10],
    }
    agent.log(
        f"造题完成：入库 {generated} 题 · 丢弃 {rejected_total} · 误解 {miscon_total} · 失败 {len(errors)}",
        topic_id=topic_id,
        level="warn" if generated == 0 else "info",
    )
    return stats


def fill_gaps(llm, concept: dict, types: list[str]) -> tuple[list[dict], list[str]]:
    """第一轮没出出来的题型，用单题模板逐个再要一次。"""
    from types import SimpleNamespace

    stub = SimpleNamespace(
        name=concept["name"],
        one_line=concept.get("one_line") or "",
        why_it_matters=concept.get("why") or "",
        verification_question="",
    )
    items: list[dict] = []
    rejected: list[str] = []
    for t in types:
        fields = quiz.build_question(llm, stub, t)
        qtype = quiz.question_type_of(fields, t)
        if fields.get("generated_by") == "fallback":
            # 模型没给出这道题，拿到的是"用自己的话讲"的兜底题。
            # 兜底题是没接 LLM 时让链路能跑的应急品，混进题库只会灌水。
            rejected.append(
                f"{quiz.TYPE_META.get(qtype, {}).get('label', qtype)}：模型没出出来（兜底题不入库）"
            )
            continue
        reason = quiz.validate_item(qtype, fields)
        if reason:
            rejected.append(f"{quiz.TYPE_META.get(qtype, {}).get('label', qtype)}：{reason}")
            continue
        fields["type"] = qtype
        fields["concept_id"] = concept["id"]
        items.append(fields)
    return items, rejected


def _persist(s, topic_id: str, items: list[dict], existing: set, by_type: Counter) -> tuple[int, int]:
    """写库 + 去重。返回 (新增, 重复)。"""
    added = 0
    dup = 0
    for item in items:
        key = quiz.stem_key(item["stem"])
        if key in existing:
            dup += 1
            continue
        existing.add(key)
        qtype = item["type"]
        q = Question(
            id=new_id("qst"),
            topic_id=topic_id,
            context="practice",
            type=qtype,
            stem=item["stem"],
            options=item.get("options") or [],
            answer_key=item.get("answer_key") or "",
            misconception_targets=item.get("misconception_targets") or [],
            concept_ids=[item["concept_id"]],
            difficulty=0.5,
            citations=build_citations(s, item["stem"], topic_id),
        )
        s.add(q)
        s.flush()
        _write_rubric(s, q, item.get("criteria") or [], qtype)
        added += 1
        by_type[qtype] += 1
    return added, dup


def _write_rubric(s, q: Question, criteria: list, qtype: str) -> None:
    rub = Rubric(
        id=new_id("rbr"),
        question_id=q.id,
        mode="checklist" if quiz.TYPE_META.get(qtype, {}).get("local") else "dimensional",
    )
    s.add(rub)
    s.flush()
    for i, c in enumerate(criteria[:6]):
        text = c.get("text", "") if isinstance(c, dict) else str(c)
        if not text:
            continue
        s.add(
            RubricCriterion(
                id=new_id("rbc"),
                rubric_id=rub.id,
                text=text,
                required=1 if (isinstance(c, dict) and c.get("required")) else 0,
                order=i,
            )
        )
    s.flush()


def coverage(topic_id: str, session) -> dict[str, Any]:
    """题库覆盖情况：每个概念有几道题、缺哪些题型 —— 前端进度条用这个。"""
    concepts = session.scalars(
        select(Concept).where(Concept.topic_id == topic_id).limit(200)
    ).all()
    have: dict[str, Counter] = {}
    total = 0
    for q in session.scalars(select(Question).where(Question.topic_id == topic_id)).all():
        for cid in q.concept_ids or []:
            have.setdefault(cid, Counter())[q.type] += 1
        total += 1

    per_concept: list[dict] = []
    for c in concepts:
        cnt = have.get(c.id, Counter())
        want = type_plan(c.content_type or "", 4)
        missing = [t for t in dict.fromkeys(want) if cnt[t] == 0]
        per_concept.append(
            {
                "concept_id": c.id,
                "name": c.name,
                "total": sum(cnt.values()),
                "by_type": dict(cnt),
                "missing_types": missing,
            }
        )
    ready = sum(1 for p in per_concept if not p["missing_types"])
    return {
        "topic_id": topic_id,
        "concepts": len(concepts),
        "questions": total,
        "ready_concepts": ready,
        "per_concept": per_concept,
    }
