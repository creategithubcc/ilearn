"""cartographer —— 概念、路线、争议、前置关系。

不替用户下结论，只建结构。地图里的每条结论都要带证据等级，
模型先验画的草图必须标 E0（文档 6.1 / P7）。
"""

from __future__ import annotations

import contextvars
import math
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any

from sqlalchemy import select

from ..db.base import new_id
from ..db.models import Claim, Concept, ConceptEdge, Misconception, Route, Topic
from ..llm import prompts
from .base import Agent

# 主题上记的目标知识点数（首次引导里选 10 / 20 / 30），建图按它裁剪。
DEFAULT_CONCEPT_TARGET = 20
MAX_CONCEPT_TARGET = 60


def _target_count(payload: dict[str, Any], topic: Topic) -> int:
    raw = payload.get("concept_target")
    if raw in (None, ""):
        raw = getattr(topic, "concept_target", None)
    try:
        n = int(raw or DEFAULT_CONCEPT_TARGET)
    except (TypeError, ValueError):
        n = DEFAULT_CONCEPT_TARGET
    return max(1, min(n, MAX_CONCEPT_TARGET))


def _goal_brief(topic: Topic) -> str:
    """把主题上的目标代码翻译成一段模型能读懂的知识点选择标准。"""
    return prompts.goal_brief(topic.goal_type)


def _pick_concepts(items: list[Any], target: int) -> list[dict]:
    """按「对目标是否必需 → 基础层优先 → 中心度高」挑出至多 target 个概念。

    模型每个切面都会多给几个候选，这里统一去重、排序、截断，
    保证「生成多少个知识点」是硬约束，而不是靠提示词自觉。
    """
    rel_rank = {"must": 0, "should": 1, "nice": 1, "may": 2, "not_now": 3}

    def sort_key(c: dict) -> tuple:
        rel = rel_rank.get(str(c.get("goal_relevance") or "should").strip().lower(), 1)
        try:
            layer = int(c.get("layer") or 1)
        except (TypeError, ValueError):
            layer = 1
        try:
            centrality = -float(c.get("centrality") or 0.5)
        except (TypeError, ValueError):
            centrality = -0.5
        return (rel, layer, centrality)

    out: list[dict] = []
    seen: set[str] = set()
    for c in sorted((x for x in items if isinstance(x, dict)), key=sort_key):
        name = str(c.get("name") or "").strip()
        if len(name) < 2 or name in seen:
            continue
        seen.add(name)
        out.append(c)
        if len(out) >= target:
            break
    return out


class CartographerAgent(Agent):
    name = "cartographer"
    display = "制图师"
    duty = "聚类概念、建关系、识别路线与争议；不替用户下结论"

    def _materials_context(self, s, topic_id: str | None, limit: int = 30) -> str:
        """把本主题已上传资料里抽出的结论拼成上下文。

        没有资料时返回空串 —— 那时地图仍是模型先验，继续标 E0；
        有资料就把结论喂进去，并按 E1（有资料支撑）落库。
        """
        if not topic_id:
            return ""
        # 新的在前：主题里结论很多时，优先用刚上传资料抽出来的
        rows = s.scalars(
            select(Claim).where(Claim.topic_id == topic_id)
            .order_by(Claim.created_at.desc())
            .limit(limit)
        ).all()
        lines = [f"- {c.text}" for c in rows if (c.text or "").strip()]
        if not lines:
            return ""
        return "已上传资料里抽出的结论（优先依据这些，别凭空发挥）：\n" + "\n".join(lines)

    def run(self, payload: dict[str, Any]) -> dict[str, Any]:
        topic_id = payload.get("topic_id")
        if not topic_id:
            return {"ok": False, "error": "缺少 topic_id"}

        # 有真实模型就走深挖（先分面再逐面并发）；mode=shallow 或 Echo 模式走原来的单调用
        if payload.get("mode") != "shallow" and getattr(self.ctx.llm, "name", "") == "openai":
            return self.deep_map(payload)

        with self.session() as s:
            topic = s.get(Topic, topic_id)
            if topic is None:
                return {"ok": False, "error": f"topic 不存在：{topic_id}"}
            if topic.map_json:
                return {"ok": True, "topic_id": topic_id, "cached": True}

            llm = self.require_llm()
            materials = self._materials_context(s, topic_id)
            target = _target_count(payload, topic)
            goal_label = prompts.goal_label(topic.goal_type)
            prompt = prompts.build(
                "P7_prereq_graph",
                topic=topic.name,
                goal_brief=_goal_brief(topic),
                count=target,
                materials=materials or "（暂无资料，按你的世界知识给）",
                json_mode=True,
            )
            data = llm.complete_json(prompt, default=None)
            if not data or not (data.get("concepts") or []):
                # 宁可不生成，也不把占位结果伪装成地图（has_map 会骗人）
                self.log("LLM 未返回概念，地图未生成", level="warn", topic_id=topic_id)
                return {"ok": False, "topic_id": topic_id, "error": "LLM 未返回概念"}

            data["concepts"] = _pick_concepts(data.get("concepts") or [], target)
            if not data["concepts"]:
                self.log("LLM 返回的概念全是空名，地图未生成", level="warn", topic_id=topic_id)
                return {"ok": False, "topic_id": topic_id, "error": "LLM 未返回有效概念"}
            evidence = "E1" if materials else "E0"
            topic.map_json = {**data, "goal": goal_label, "concept_target": target}
            topic.map_evidence_level = evidence
            self._materialize(s, topic, data, limit=target)
            s.commit()

        n_concepts = len(data.get("concepts", []))
        self.log(f"生成地图：{n_concepts} 概念（目标 {target} · {evidence}）", topic_id=topic_id)
        return {"ok": True, "topic_id": topic_id, "concepts": n_concepts, "concept_target": target}

    # ---------------------------------------------------------------- 深挖建图

    def deep_map(self, payload: dict[str, Any]) -> dict[str, Any]:
        """先分面，再逐面并发深挖 —— 榨干模型对这个主题的知识。

        一次让模型吐 40 个概念，只会得到一堆空壳（"重要性""发展历程"）。
        先问 8-10 个切面，再对每个切面并发要 8 个概念：质量高得多，也能并发。
        顺带把每个概念的常见误解和验证问题一起要出来，直接喂给出题。
        """
        topic_id = payload["topic_id"]
        force = bool(payload.get("force"))

        def bounded(key: str, default: int, lo: int, hi: int) -> int:
            try:
                value = int(payload.get(key, default) or default)
            except (TypeError, ValueError):
                value = default
            return max(lo, min(value, hi))

        with self.session() as s:
            topic = s.get(Topic, topic_id)
            if topic is None:
                return {"ok": False, "error": f"topic 不存在：{topic_id}"}
            if topic.map_json and not force:
                return {"ok": True, "topic_id": topic_id, "cached": True}
            topic_name = topic.name
            goal_code = topic.goal_type or prompts.DEFAULT_GOAL
            goal_brief = prompts.goal_brief(goal_code)
            goal_label = prompts.goal_label(goal_code)
            target = _target_count(payload, topic)
            existing = [
                c.name
                for c in s.scalars(select(Concept).where(Concept.topic_id == topic_id).limit(300))
            ]
            materials = self._materials_context(s, topic_id)

        # 切面规模跟着「要生成多少个知识点」走：每面多要 2 个候选，最后按目标相关度裁到 target。
        # 显式传了 facets/per_facet 的调用方（调试/重跑）仍按它自己的参数来。
        if payload.get("facets") or payload.get("per_facet"):
            n_facets = bounded("facets", 6, 3, 12)
            per_facet = bounded("per_facet", 6, 3, 14)
        else:
            n_facets = max(3, min(8, round(target / 5)))
            per_facet = max(3, min(14, math.ceil(target / n_facets) + 2))
        concurrency = bounded("concurrency", 6, 1, 8)

        llm = self.require_llm()

        # ① 切面
        facets_data = llm.complete_json(
            prompts.build(
                "P25_facets",
                topic=topic_name,
                goal_brief=goal_brief,
                facet_count=n_facets,
                materials=materials or "（暂无资料，按你的世界知识给）",
                json_mode=True,
            ),
            default=None,
        )
        facets = [
            {"name": str(f.get("name") or "").strip(), "scope": str(f.get("scope") or "").strip()}
            for f in ((facets_data or {}).get("facets") or [])[:n_facets]
            if str(f.get("name") or "").strip()
        ]
        if not facets:
            self.log("模型没给出切面，退回单调用建图", level="warn", topic_id=topic_id)
            return self.run({**payload, "mode": "shallow"})

        self.log(
            f"分出 {len(facets)} 个切面：{'、'.join(f['name'] for f in facets[:5])}…",
            topic_id=topic_id,
        )

        # ② 并发逐面深挖（这一步不碰数据库）
        seen: set[str] = set(existing)
        collected: list[tuple[str, list[dict]]] = []
        errors: list[str] = []
        with ThreadPoolExecutor(max_workers=concurrency) as pool:
            futs = {}
            for f in facets:
                prompt = prompts.build(
                    "P26_facet_concepts",
                    topic=topic_name,
                    facet=f["name"],
                    scope=f["scope"],
                    goal_brief=goal_brief,
                    existing="、".join(sorted(seen)[:60]) or "（暂无）",
                    materials=materials or "（暂无资料，按你的世界知识给）",
                    count=per_facet,
                    json_mode=True,
                )
                # copy_context：让并发调用继承 user_id / kind，账本才有归属
                futs[
                    pool.submit(
                        contextvars.copy_context().run,
                        lambda p=prompt: llm.complete_json(p, default=None, temperature=0.4),
                    )
                ] = f
            for fut in as_completed(futs):
                f = futs[fut]
                try:
                    data = fut.result()
                except Exception as exc:  # noqa: BLE001 - 一个切面失败不拖垮整批
                    errors.append(f"{f['name']}：{type(exc).__name__} {exc}"[:200])
                    continue
                items = [
                    c
                    for c in ((data or {}).get("concepts") or [])[: per_facet + 2]
                    if isinstance(c, dict)
                ]
                collected.append((f["name"], items))
                for c in items:
                    nm = str(c.get("name") or "").strip()
                    if nm:
                        seen.add(nm)

        # ③ 按「对目标是否必需」裁到用户要的知识点数，再落库
        existing_names = set(existing)
        candidates = [
            c
            for _facet, items in collected
            for c in items
            if str(c.get("name") or "").strip() not in existing_names
        ]
        picked = _pick_concepts(candidates, target)
        self.log(
            f"候选 {len(candidates)} 个概念，按目标「{goal_label}」裁到 {len(picked)} / {target} 个",
            topic_id=topic_id,
        )
        added = 0
        miscon_total = 0
        edges = 0
        name_to_id: dict[str, str] = {}
        prereq_pairs: list[tuple[str, str]] = []
        with self.session() as s:
            for c in picked:
                nm = str(c.get("name") or "").strip()
                if len(nm) < 2:
                    continue
                dup = s.scalar(
                    select(Concept).where(Concept.topic_id == topic_id, Concept.name == nm)
                )
                if dup is not None:
                    name_to_id[nm] = dup.id
                    continue

                ct = str(c.get("content_type") or "fact").lower()
                if ct not in ("fact", "mechanism", "comparison", "procedure", "judgment", "expression"):
                    ct = "fact"
                cid = new_id("cpt")
                s.add(
                    Concept(
                        id=cid,
                        topic_id=topic_id,
                        name=nm,
                        aliases=c.get("aliases") or [],
                        one_line=str(c.get("one_line") or "")[:300],
                        why_it_matters=str(c.get("why_it_matters") or "")[:300],
                        layer=int(c.get("layer", 1) or 1),
                        content_type=ct,
                        centrality=float(c.get("centrality", 0.5) or 0.5),
                        goal_relevance=str(c.get("goal_relevance") or "must")[:8],
                        prerequisites=c.get("prerequisites") or [],
                        verification_question=str(c.get("verification") or "")[:300],
                    )
                )
                s.flush()
                name_to_id[nm] = cid
                added += 1

                for p in (c.get("prerequisites") or [])[:5]:
                    pn = str(p).strip()
                    if pn:
                        prereq_pairs.append((pn, nm))

                for m in (c.get("misconceptions") or [])[:3]:
                    if not isinstance(m, dict):
                        continue
                    stmt = str(m.get("statement") or "").strip()
                    if len(stmt) < 4:
                        continue
                    s.add(
                        Misconception(
                            id=new_id("msc"),
                            concept_id=cid,
                            statement=stmt[:300],
                            correction=str(m.get("correction") or "")[:300],
                            detected_by="cartographer",
                        )
                    )
                    miscon_total += 1
                s.flush()

            seen_pairs: set[tuple[str, str]] = set()
            for pn, cn in prereq_pairs:
                pid = name_to_id.get(pn)
                cid = name_to_id.get(cn)
                if pid and cid and pid != cid and (pid, cid) not in seen_pairs:
                    seen_pairs.add((pid, cid))
                    s.add(
                        ConceptEdge(id=new_id("ced"), from_id=pid, to_id=cid, type="prerequisite")
                    )
                    edges += 1

            # 一个概念都没落下来 = 这批切面全挂了（限流/超时）。绝不能把空地图
            # 写成「完成」：以前会覆盖掉旧地图并返回 ok，用户看到的是「跑完了」
            # 却什么都没有。这里回滚并报失败，交给 runtime 按重试策略再跑。
            if not name_to_id:
                s.rollback()
                detail = "；".join(errors[:3]) or "模型没有返回任何概念"
                return {
                    "ok": False,
                    "topic_id": topic_id,
                    "error": f"建图没有产出任何概念：{detail}"[:500],
                }

            t = s.get(Topic, topic_id)
            t.map_json = {
                "facets": [f["name"] for f in facets],
                "concepts": sorted(name_to_id),
                "mode": "deep",
                "goal": goal_label,
                "concept_target": target,
                "generated": added,
            }
            t.map_evidence_level = "E1" if materials else "E0"
            s.commit()

        self.log(
            f"深挖完成：目标「{goal_label}」· 知识点 {added}/{target} · {len(facets)} 切面 · "
            f"误解 {miscon_total} · 前置关系 {edges}"
            + (f" · 失败 {len(errors)}" if errors else ""),
            topic_id=topic_id,
            level="warn" if added == 0 else "info",
        )
        return {
            "ok": True,
            "topic_id": topic_id,
            "mode": "deep",
            "goal": goal_label,
            "concept_target": target,
            "facets": [f["name"] for f in facets],
            "concepts": added,
            "misconceptions": miscon_total,
            "edges": edges,
            "errors": errors[:10],
        }

    def _materialize(self, s, topic: Topic, data: dict, limit: int = DEFAULT_CONCEPT_TARGET) -> None:
        """把 JSON 地图落成 concept / route / edge 行，供地图页与诊断使用。

        模型给的 concept id 是它自己编的（如 "c3"），落库时必须换成我们生成的
        `cpt_*`，否则 edges 里全是悬空引用，地图页一条边都画不出来。
        """
        id_map: dict[str, str] = {}
        for c in data.get("concepts", [])[:limit]:
            name = (c.get("name") or "").strip()
            if not name:
                continue
            cid = new_id("cpt")
            s.add(
                Concept(
                    id=cid,
                    topic_id=topic.id,
                    name=name,
                    aliases=c.get("aliases") or [],
                    one_line=c.get("one_line", "") or "",
                    why_it_matters=c.get("why_it_matters", "") or "",
                    layer=int(c.get("layer", 0) or 0),
                    content_type=c.get("content_type", "fact") or "fact",
                    centrality=float(c.get("centrality", 0.5) or 0.5),
                    goal_relevance=c.get("goal_relevance", "must") or "must",
                    prerequisites=c.get("prerequisites") or [],
                    verification_question=c.get("verification", "") or "",
                )
            )
            for key in (str(c.get("id") or "").strip(), name):
                if key:
                    id_map.setdefault(key, cid)
        s.flush()

        for r in data.get("routes", [])[:12]:
            s.add(
                Route(
                    id=new_id("rte"),
                    topic_id=topic.id,
                    name=(r.get("name") or "").strip(),
                    core_claim=r.get("core_claim", "") or "",
                    representative_works=r.get("representative_works") or [],
                    weakness=r.get("weakness", "") or "",
                )
            )

        seen_edges: set[tuple[str, str, str]] = set()
        for e in data.get("edges", [])[:80]:
            a = id_map.get(str(e.get("from") or "").strip())
            b = id_map.get(str(e.get("to") or "").strip())
            if not a or not b or a == b:
                continue  # 端点解析不出来就不落悬空边
            etype = e.get("type", "prerequisite") or "prerequisite"
            key = (a, b, etype)
            if key in seen_edges:
                continue
            seen_edges.add(key)
            s.add(
                ConceptEdge(id=new_id("ced"), from_id=a, to_id=b, type=etype)
            )

        # 地图状态由调用方落（run/deep_map 各自写 topic.map_json），这里只落行
