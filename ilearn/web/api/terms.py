"""术语图谱 API：生成术语知识谱系（后台任务）+ 取图 + 历史列表。

挂在 /api/ 前缀下。入队后由引擎 worker 调用 termchain 代理产出有向图，
前端轮询 /api/terms/<id> 取结果。
"""

from __future__ import annotations

from collections import deque
from typing import Any

from flask import g, jsonify, request
from sqlalchemy import select

from ...db.base import new_id
from ...db.models import Concept, ConceptEdge, LearnerProfile, TermChain, Topic
from ...engine import cas
from .. import deps, limits, quota
from . import api_bp


def _clamp_int(v: Any, lo: int, hi: int, default: int) -> int:
    try:
        n = int(v)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return default
    return max(lo, min(n, hi))


@api_bp.post("/terms")
def create_term_chain():
    """建一条术语谱系任务：限流拦截 → 落库 → 入队后台 termchain。"""
    uid = g.get("uid", "")
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        data = {}  # 列表/标量 body 也不能 500
    seed = (data.get("seed") or "").strip()[:200]  # 种子术语，200 字封顶，防灌爆 prompt
    if not seed:
        return jsonify({"ok": False, "error": "请填写种子术语"}), 400

    breadth = _clamp_int(data.get("breadth", 8), 2, 8, 8)
    forward_depth = _clamp_int(data.get("forward_depth", 2), 0, 4, 2)
    backward_depth = _clamp_int(data.get("backward_depth", 2), 0, 4, 2)
    branch = _clamp_int(data.get("branch", 3), 1, 4, 3)

    with deps.db() as s:
        denied = limits.queue_guard(s, uid, exempt=quota.is_exempt(s, uid))
        if denied:
            return denied
        # 同一个种子已经有一条还没跑完的谱系时，不再重复入队：
        # 页面刷新后「生成图谱」按钮恢复可点，用户再点一次就堆出第二条一模一样的
        # 后台任务，浮层里出现两个「术语图谱生成 进行中」。这里把重复点击收敛到原任务。
        dup = s.scalar(
            select(TermChain)
            .where(
                TermChain.user_id == uid,
                TermChain.seed == seed,
                TermChain.status.in_(("pending", "running")),
            )
            .order_by(TermChain.created_at.desc())
        )
        if dup is not None:
            return jsonify({"ok": True, "chain_id": dup.id, "queued": False, "duplicate": True})

    cid = new_id("trm")
    with deps.db() as s:
        s.add(
            TermChain(
                id=cid,
                user_id=uid,
                seed=seed,
                params_json={
                    "breadth": breadth,
                    "forward_depth": forward_depth,
                    "backward_depth": backward_depth,
                    "branch": branch,
                },
                status="pending",
            )
        )
        s.commit()

    with deps.db() as s:
        cas.enqueue(
            s, "chain", {"term_chain_id": cid, "user_id": uid}, user_id=uid
        )
    deps.runtime().wake("chain.requested", f"术语谱系生成：{seed}", actor="termchain")
    return jsonify({"ok": True, "chain_id": cid, "queued": True})


@api_bp.get("/terms/<chain_id>")
def get_term_chain(chain_id: str):
    """取一条术语谱系的当前状态与图。"""
    with deps.db() as s:
        row = s.get(TermChain, chain_id)
        if row is None:
            return jsonify({"ok": False, "error": "谱系不存在"}), 404
        # 严格比较：空 user_id 的历史行对任何人都不可见（不能用 `if row.user_id and ...` 短路）
        if row.user_id != g.get("uid", ""):
            return jsonify({"ok": False, "error": "无权访问"}), 403
        return jsonify(
            {
                "ok": True,
                "id": row.id,
                "seed": row.seed,
                "params": row.params_json or {},
                "graph": row.graph_json or None,
                "status": row.status,
                "error": row.error,
                "adopted_topic_id": row.adopted_topic_id or "",
                "created_at": row.created_at.isoformat() if row.created_at else "",
            }
        )


@api_bp.post("/terms/<chain_id>/adopt")
def adopt_term_chain(chain_id: str):
    """把图谱里勾选的概念加入学习舱。

    两种落点：新建一张专属专题（默认，重复加入时复用），或并入已有主题。
    只落地数据：不触发建图 / 造题、不扣额度、不新建会话、不写学习者掌握度。
    节点按 (topic_id, name) 幂等去重，同名已存在的一律跳过。
    """
    uid = g.get("uid", "")
    if not uid:
        return jsonify({"ok": False, "error": "未登录"}), 401
    data = request.get_json(silent=True) or {}
    names = [str(n).strip() for n in (data.get("names") or []) if str(n).strip()]
    if not names:
        return jsonify({"ok": False, "error": "请先选择要加入的概念"}), 400
    new_topic = bool(data.get("new_topic"))
    topic_id = str(data.get("topic_id") or "").strip()

    with deps.db() as s:
        chain = s.get(TermChain, chain_id)
        if chain is None:
            return jsonify({"ok": False, "error": "谱系不存在"}), 404
        if chain.user_id != uid:
            return jsonify({"ok": False, "error": "无权访问"}), 403
        if chain.status != "done" or not chain.graph_json:
            return jsonify({"ok": False, "error": "该图谱尚未生成完成"}), 400
        seed_text = chain.seed or "术语图谱"

        # 先解析图并过滤 names：deps.db() 正常退出会 commit，若等建完专题再校验，
        # 一次「全部名字都不在图里」的请求也会留下一个空专题
        graph = chain.graph_json if isinstance(chain.graph_json, dict) else {}
        nodes = [n for n in (graph.get("nodes") or []) if isinstance(n, dict) and n.get("name")]
        edges = [e for e in (graph.get("edges") or []) if isinstance(e, dict)]
        by_name = {n["name"]: n for n in nodes}
        # 只认这张图里的节点：前端带过来的过期 / 伪造名字一律忽略
        names = [n for n in dict.fromkeys(names) if n in by_name]
        if not names:
            return jsonify({"ok": False, "error": "所选概念不在这张图谱里，请重新载入后再试"}), 400

        # ---- 目标专题：新建 / 复用 / 并入，全部校验归属且必须写 user_id ----
        created_new = False
        if new_topic:
            prev = None
            if chain.adopted_topic_id:
                prev = s.scalar(
                    select(Topic).where(
                        Topic.id == chain.adopted_topic_id, Topic.user_id == uid
                    )
                )
            if prev is not None:
                t = prev
            else:
                t = Topic(
                    id=new_id("tpc"),
                    user_id=uid,
                    name=seed_text,
                    one_line=f"来自术语图谱「{seed_text}」",
                    goal_type="map",
                )
                s.add(t)
                s.flush()
                prof = s.scalar(
                    select(LearnerProfile).where(
                        LearnerProfile.user_id == uid, LearnerProfile.topic_id == t.id
                    )
                )
                if prof is None:
                    s.add(
                        LearnerProfile(
                            user_id=uid, topic_id=t.id, goal_type="map", time_budget=30
                        )
                    )
                created_new = True
        else:
            if not topic_id:
                return jsonify({"ok": False, "error": "请选择目标主题"}), 400
            t = s.scalar(select(Topic).where(Topic.id == topic_id, Topic.user_id == uid))
            if t is None:
                return jsonify({"ok": False, "error": "目标主题不存在或无权访问"}), 403
        tid, topic_name = t.id, t.name

        # ---- 图结构：以种子为根 BFS 分层，决定 layer / centrality ----
        adj: dict[str, set[str]] = {n["name"]: set() for n in nodes}
        for e in edges:
            a, b = e.get("from"), e.get("to")
            if a in adj and b in adj:
                adj[a].add(b)
                adj[b].add(a)
        seed_name = next((n["name"] for n in nodes if n.get("side") == "center"), seed_text)
        depth = {seed_name: 0}
        q = deque([seed_name])
        while q:
            cur = q.popleft()
            for nx in adj.get(cur, ()):
                if nx not in depth:
                    depth[nx] = depth[cur] + 1
                    q.append(nx)

        existing = {
            c.name: c
            for c in s.scalars(
                select(Concept).where(
                    Concept.topic_id == tid, Concept.name.in_(list(dict.fromkeys(names)))
                )
            ).all()
        }
        id_by_name: dict[str, str] = {n: c.id for n, c in existing.items()}
        adopted: list[str] = []
        skipped: list[str] = []
        for name in dict.fromkeys(names):
            if name not in by_name:
                continue
            if name in id_by_name:
                skipped.append(name)
                continue
            node = by_name[name]
            d = depth.get(name, 1)
            side = node.get("side") or "forward"
            c = Concept(
                id=new_id("cpt"),
                topic_id=tid,
                name=name,
                one_line=str(node.get("one_line") or ""),
                # 先学奠基（近）、再学衍生（远），种子排最前
                layer=(0 if side == "center" else d + (0 if side == "backward" else 2)),
                content_type="fact",
                # 低于默认 0.5：不挤掉主题里原有概念在 /api/plan、/api/today 的排序
                centrality=max(0.15, round(0.45 - 0.05 * d, 3)),
                goal_relevance="must",  # 否则 /api/today 的新学候选挑不到
                source_chain_id=chain_id,
            )
            s.add(c)
            s.flush()
            id_by_name[name] = c.id
            adopted.append(name)

        # ---- 关系：prereq 写 prerequisites；两类边都落成「学习先后」的 ConceptEdge ----
        prereq: dict[str, list[str]] = {}
        seen_edges: set[tuple[str, str]] = set()
        for e in edges:
            a, b = e.get("from"), e.get("to")
            if a not in id_by_name or b not in id_by_name or a == b:
                continue
            if (e.get("type") or "") == "prereq":
                prereq.setdefault(b, []).append(a)
            key = (id_by_name[a], id_by_name[b])
            if key in seen_edges:
                continue
            seen_edges.add(key)
            if not s.scalar(
                select(ConceptEdge).where(
                    ConceptEdge.from_id == key[0],
                    ConceptEdge.to_id == key[1],
                    ConceptEdge.type == "prerequisite",
                )
            ):
                s.add(ConceptEdge(from_id=key[0], to_id=key[1], type="prerequisite"))
        for name, pres in prereq.items():
            if name not in adopted:  # 不改动已有概念
                continue
            c = s.get(Concept, id_by_name[name])
            if c is not None:
                c.prerequisites = list(dict.fromkeys(list(c.prerequisites or []) + pres))

        chain.adopted_topic_id = tid
        s.commit()

    deps.bus().publish(
        "term.adopted",
        f"术语图谱「{seed_text}」加入学习舱：{len(adopted)} 个概念",
        actor="termchain",
        topic_id=tid,
    )
    return jsonify(
        {
            "ok": True,
            "topic_id": tid,
            "topic_name": topic_name,
            "created_new": created_new,
            "adopted": adopted,
            "skipped": skipped,
        }
    )


@api_bp.get("/terms")
def list_term_chains():
    """当前用户的术语谱系历史（最新在前）。"""
    uid = g.get("uid", "")
    with deps.db() as s:
        rows = s.scalars(
            select(TermChain)
            .where(TermChain.user_id == uid)
            .order_by(TermChain.created_at.desc())
            .limit(30)
        ).all()
        return jsonify(
            {
                "ok": True,
                "chains": [
                    {
                        "id": r.id,
                        "seed": r.seed,
                        "status": r.status,
                        "params": r.params_json or {},
                        # graph_json 是模型产物，历史数据里可能不是对象（列表/字符串）。
                        # 直接 .get 会 500 整个列表 —— 一条坏图不该拖垮整页。
                        "nodes": (
                            len(r.graph_json.get("nodes") or [])
                            if isinstance(r.graph_json, dict)
                            else 0
                        ),
                        "adopted_topic_id": r.adopted_topic_id or "",
                        "created_at": r.created_at.isoformat() if r.created_at else "",
                    }
                    for r in rows
                ],
            }
        )
