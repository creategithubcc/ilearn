"""termchain —— 术语知识谱系挖掘。

给定种子术语 + 广度 + 前后向深度，让 LLM 产出一张有向知识谱系图：
- center  ：种子术语本身
- backward：往前追溯的奠基概念（type=prereq，A 是 B 的前置/基础）
- forward ：往后延伸的衍生概念（type=leads_to，A 引出/支撑 B）

落 TermChain.graph_json，与学习地图（Concept/Topic）完全解耦，不污染学习路径数据。
"""

from __future__ import annotations

import dataclasses
import json
import math
import time
from collections import defaultdict, deque
from typing import Any

from ..db.models import TermChain
from ..llm import prompts
from ..llm.client import OpenAICompatClient, _strip_fence
from .base import Agent

# 图谱要一次性吐出整张 JSON，比普通问答慢得多，单独放宽读超时
TERM_LLM_TIMEOUT = 300


class TermChainAgent(Agent):
    name = "termchain"
    display = "术语谱系"
    duty = "给定种子术语，挖掘前后向知识谱系，产出有向图"

    def run(self, payload: dict[str, Any]) -> dict[str, Any]:
        chain_id = payload.get("term_chain_id")
        if not chain_id:
            return {"ok": False, "error": "缺少 term_chain_id"}

        # 只在准备阶段短暂持有 session：LLM 调用可能 300 秒，
        # 期间一直开着连接/事务会占住 SQLite 并让前台写接口排队甚至 locked。
        with self.session() as s:
            row = s.get(TermChain, chain_id)
            if row is None:
                return {"ok": False, "error": f"TermChain 不存在：{chain_id}"}
            seed = (row.seed or "").strip()
            p = row.params_json or {}
            if not seed:
                row.status = "failed"
                row.error = "种子术语为空"
                s.commit()
                return {"ok": False, "error": "种子术语为空"}

            # 夹紧，避免一次生成爆炸式 LLM 调用
            breadth = max(2, min(int(p.get("breadth", 8) or 8), 8))
            forward_depth = max(0, min(int(p.get("forward_depth", 2) or 2), 4))
            backward_depth = max(0, min(int(p.get("backward_depth", 2) or 2), 4))
            branch = max(1, min(int(p.get("branch", 3) or 3), 4))

            row.status = "running"
            row.params_json = {
                "breadth": breadth,
                "forward_depth": forward_depth,
                "backward_depth": backward_depth,
                "branch": branch,
            }
            s.commit()

        def _mark_failed(msg: str) -> None:
            with self.session() as s2:
                row2 = s2.get(TermChain, chain_id)
                if row2 is not None:
                    row2.status = "failed"
                    row2.error = msg[:300]
                    s2.commit()

        llm = self.require_llm()
        # 推理型端点常常 120 秒连首字节都发不出来，原来 3×120s 全部空等
        # （实测 6 分钟后才报错）。用任务专用副本放宽超时并关掉重试：
        # 只影响本任务，不改全局配置，也不会重复烧 token。
        if isinstance(llm, OpenAICompatClient):
            llm = OpenAICompatClient(
                dataclasses.replace(llm.cfg, timeout=TERM_LLM_TIMEOUT, max_retries=0)
            )

        work_id = str(payload.get("work_id") or "")

        def _progress(percent: float, note: str = "") -> None:
            """把进度写回 work_item（/api/jobs 画进度条）。失败不影响生成。"""
            if not work_id:
                return
            try:
                from ..db import new_session
                from ..engine import cas

                with new_session() as ps:
                    cas.set_progress(ps, work_id, 0, 1, note, percent=percent)
            except Exception:  # noqa: BLE001 - 进度只是装饰
                pass

        # 一次长调用拿不到「第几步/共几步」，改用模型已吐出的字数估算百分比：
        # 边生成边推进，用户能看出任务在动，而不是盯着「进行中 3 分钟」。
        # 曲线取 90% 渐近线，避免正常输出时提前撞到 100%。
        _progress(1, "准备生成谱系")
        parts: list[str] = []
        chars = 0
        last_push = 0.0
        raw = ""
        try:
            streamed = llm.stream(
                prompts.build(
                    "P27_termchain",
                    seed=seed,
                    breadth=breadth,
                    forward_depth=forward_depth,
                    backward_depth=backward_depth,
                    branch=branch,
                    json_mode=True,
                ),
                json_mode=True,
                temperature=0.3,
            )
            for piece in streamed:
                parts.append(piece)
                chars += len(piece)
                now = time.monotonic()
                if now - last_push >= 1.5:
                    last_push = now
                    pct = 90 * (1 - math.exp(-chars / 2500))
                    _progress(pct, f"模型生成中 · 已收到 {chars} 字")
            raw = "".join(parts)
            _progress(95, "清洗与裁剪谱系")
        except Exception as exc:  # noqa: BLE001
            raw = str(exc)
            timed_out = "timed out" in raw.lower() or "timeout" in raw.lower()
            msg = (
                "模型响应超时：请把广度 / 前后深度调小后再试，或稍后重试"
                if timed_out
                else f"LLM 调用失败：{raw}"
            )
            _mark_failed(msg)
            self.log(
                f"术语谱系 LLM 失败：{msg}",
                level="error",
                payload={"chain_id": chain_id},
            )
            return {"ok": False, "error": msg}

        try:
            data = json.loads(_strip_fence(raw))
        except (json.JSONDecodeError, TypeError):
            data = None

        graph = self._normalize(seed, data, forward_depth, backward_depth)
        if not graph or not graph.get("nodes"):
            msg = "LLM 未返回有效节点（可能未配置 LLM 密钥）"
            _mark_failed(msg)
            self.log("术语谱系未返回节点", level="warn", payload={"chain_id": chain_id})
            return {"ok": False, "error": msg}

        with self.session() as s:
            row = s.get(TermChain, chain_id)
            if row is not None:
                row.graph_json = graph
                row.status = "done"
                s.commit()
        _progress(100, "完成")

        self.log(
            f"术语谱系完成：{seed} · 节点 {len(graph.get('nodes', []))} · 边 {len(graph.get('edges', []))}",
            payload={"chain_id": chain_id},
        )
        return {
            "ok": True,
            "chain_id": chain_id,
            "nodes": len(graph.get("nodes", [])),
            "edges": len(graph.get("edges", [])),
        }

    def _normalize(
        self,
        seed: str,
        data: dict | None,
        forward_depth: int = 2,
        backward_depth: int = 2,
        /,
    ) -> dict:
        """清洗 LLM 输出：补全中心节点、规范边、去重，并**强制裁到请求的深度**。

        模型经常不守「往前走 2 步」的约束，自己多连一层；前端按图的 BFS 深度
        渲染，用户就会看到「明明选的 2 步却出现深度 3」。这里从种子出发做定向
        + 无向 BFS，把超深的节点和边直接裁掉。
        """
        if not isinstance(data, dict):
            data = {}  # 模型偶尔返回列表/字符串，不能直接 .get
        nodes_in = [n for n in (data.get("nodes") or []) if isinstance(n, dict)]
        edges_in = [e for e in (data.get("edges") or []) if isinstance(e, dict)]

        names: dict[str, dict] = {}
        names[seed] = {"name": seed, "one_line": "", "side": "center"}

        for n in nodes_in:
            nm = str(n.get("name") or "").strip()
            if len(nm) < 1:
                continue
            side = str(n.get("side") or "").strip().lower()
            if side not in ("center", "backward", "forward"):
                side = "center" if nm == seed else "forward"
            one_line = str(n.get("one_line") or "")[:300]
            if nm not in names:
                names[nm] = {"name": nm, "one_line": one_line, "side": side}
            elif not names[nm]["one_line"] and one_line:
                names[nm]["one_line"] = one_line

        seen_edges: set[tuple[str, str, str]] = set()
        edges: list[dict] = []
        for e in edges_in:
            frm = str(e.get("from") or "").strip()
            to = str(e.get("to") or "").strip()
            if not frm or not to or frm == to:
                continue
            typ = str(e.get("type") or "").strip().lower()
            if typ not in ("prereq", "leads_to"):
                typ = "leads_to"
            key = (frm, to, typ)
            if key in seen_edges:
                continue
            seen_edges.add(key)
            for ep in (frm, to):
                if ep not in names:
                    names[ep] = {"name": ep, "one_line": "", "side": "forward"}
            edges.append({"from": frm, "to": to, "type": typ})

        # 按请求深度裁剪：定向距离判断「往前/往后各走了几步」，
        # 无向距离兜住交叉边造成的视觉深度。
        edges = self._prune_depth(
            list(names.values()), edges, seed, forward_depth, backward_depth
        )
        kept = {seed} | {e["from"] for e in edges} | {e["to"] for e in edges}
        nodes = [n for n in names.values() if n["name"] in kept]
        return {"nodes": nodes, "edges": edges}

    @staticmethod
    def _prune_depth(
        nodes: list[dict],
        edges: list[dict],
        seed: str,
        forward_depth: int,
        backward_depth: int,
    ) -> list[dict]:
        """只保留请求深度内的边；孤立的相关术语不受影响（它们不构成链）。"""
        fwd: dict[str, list[str]] = defaultdict(list)   # leads_to：种子 → 衍生
        bwd: dict[str, list[str]] = defaultdict(list)   # prereq 反向：概念 → 奠基
        und: dict[str, list[str]] = defaultdict(list)
        for e in edges:
            und[e["from"]].append(e["to"])
            und[e["to"]].append(e["from"])
            if e["type"] == "leads_to":
                fwd[e["from"]].append(e["to"])
            else:  # prereq: from 是 to 的前置，从 to 往回走
                bwd[e["to"]].append(e["from"])

        def dist(adj: dict[str, list[str]], cap: int) -> dict[str, int]:
            d = {seed: 0}
            q = deque([seed])
            while q:
                u = q.popleft()
                if d[u] >= cap:
                    continue
                for v in adj.get(u, ()):
                    if v not in d:
                        d[v] = d[u] + 1
                        q.append(v)
            return d

        # 方向距离用「不限深度」的版本：dist(cap) 会把超出 cap 的节点藏起来，
        # 那样 forward_depth=0 / backward_depth=0 就什么都裁不掉。
        fd = dist(fwd, 10**6)
        bd = dist(bwd, 10**6)
        ud = dist(und, max(forward_depth, backward_depth))
        # dist() 只在 cap 内记录节点：超出 cap 的连通节点根本不在字典里。
        # 所以「和种子连通但没被访问到」= 太深，同样要丢。先算出种子的
        # 整个连通分量（不限深度），避免把模型画成独立一簇的术语整片删掉。
        connected = set(dist(und, 10**6))
        keep = {seed}
        for n in nodes:
            name = n["name"]
            if name == seed:
                continue
            f, b = fd.get(name), bd.get(name)
            # 视觉深度（无向）超了就直接丢；交叉边不再制造「第 3 层」。
            if name in connected and name not in ud:
                continue
            if name in ud and ud[name] > max(forward_depth, backward_depth):
                continue
            # 只走前向但超过 forward_depth，或只走后向但超过 backward_depth。
            if f is not None and f > forward_depth and (b is None or b > backward_depth):
                continue
            if b is not None and b > backward_depth and (f is None or f > forward_depth):
                continue
            keep.add(name)

        return [e for e in edges if e["from"] in keep and e["to"] in keep]
