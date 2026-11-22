"""interviewer —— 模拟面试提问与追问。

硬规则：不判分、不讲解、不诱导（文档 4.2）。
"你确定吗？"单独问一次是压力，连问三次就是 PUA —— 合法压力必须给新条件。
"""

from __future__ import annotations

import json
import re
from typing import Any

from ..db.models import Topic
from ..llm import prompts
from ..retrieval import hybrid
from .base import Agent


class InterviewerAgent(Agent):
    name = "interviewer"
    display = "面试官"
    duty = "模拟面试提问与追问；不判分、不讲解、不诱导"

    def build_prompt(self, payload: dict[str, Any]) -> str:
        """组装本轮提问的完整 prompt。流式接口需要先拿到 prompt 再逐 token 推。"""
        history = payload.get("history") or []
        topic_id = payload.get("topic_id")
        # 面试官以前完全不知道资料：只吃 history，追问凭模型自由发挥。
        # 现在按最近一轮对话检索本主题资料，让追问围着用户自己那份材料展开。
        # 逐字段封顶：scene/difficulty/pressure/background/domain 都来自客户端请求体，
        # 不截断的话可被塞进接近请求体上限（20MB）的文本，一次调用击穿 char_budget。
        scene = (payload.get("scene") or "通用理解面")[:80]
        difficulty = (payload.get("difficulty") or "中等")[:40]
        # 压力面默认就是高压；其余场景默认中等，调用方显式传了以传入为准。
        pressure = (payload.get("pressure") or ("高" if scene == "快问快答压力面" else "中"))[:40]
        # 带主题名当「方向」：否则美食、历史这类非技术主题会被写成
        # 「该领域方向的资深面试官」，模型很容易又滑回技术面。
        domain = (payload.get("domain") or self._topic_name(topic_id) or "该领域")[:200]
        return prompts.build(
            "P9_interviewer",
            domain=domain,
            scene=scene,
            difficulty=difficulty,
            pressure=pressure,
            background=(payload.get("background") or "未填写")[:2000],
            material=self._material(history, topic_id),
            history=self._fmt(history),
            **prompts.interview_profile(scene, difficulty, pressure),
        )

    # 模型偶尔不守 JSON-only 约定：把分析过程写进正文，再在末尾补一个
    # {"action":"question","content":"..."}。直接 `startswith("{")` 会把整段
    # 分析当成终止指令，或者把分析原样当问题展示。这里统一做容错提取。
    _QUESTION_KEYS = ("question", "content", "text", "message")

    @staticmethod
    def _json_objects(text: str) -> list[dict]:
        """从任意文本里捞出所有能解析的 JSON 对象（按出现顺序）。"""
        out: list[dict] = []
        i, n = 0, len(text)
        while i < n:
            if text[i] != "{":
                i += 1
                continue
            depth = 0
            in_str = False
            esc = False
            for j in range(i, n):
                ch = text[j]
                if in_str:
                    if esc:
                        esc = False
                    elif ch == "\\":
                        esc = True
                    elif ch == '"':
                        in_str = False
                elif ch == '"':
                    in_str = True
                elif ch == "{":
                    depth += 1
                elif ch == "}":
                    depth -= 1
                    if depth == 0:
                        try:
                            obj = json.loads(text[i : j + 1])
                        except (json.JSONDecodeError, ValueError):
                            obj = None
                        if isinstance(obj, dict):
                            out.append(obj)
                        i = j
                        break
            i += 1
        return out

    def _question_from(self, obj: dict) -> str:
        for key in self._QUESTION_KEYS:
            val = obj.get(key)
            if isinstance(val, str) and val.strip():
                return val.strip()
        return ""

    def parse(self, text: str, depth: int) -> dict[str, Any]:
        """把模型输出归一成 ask / end。流式与非流式共用，行为保持一致。"""
        text = (text or "").strip()
        if not text:
            return {"ok": False, "error": "模型没有返回问题"}

        # 1) 优先信任模型自己给出的 JSON（可能前面混着分析文字）。
        objects = self._json_objects(text)
        for obj in reversed(objects):
            action = str(obj.get("action") or obj.get("type") or "").strip().lower()
            if action in ("end", "stop", "finish", "done"):
                reason = str(
                    obj.get("reason") or obj.get("message") or obj.get("content") or ""
                ).strip()
                return {"ok": True, "action": "end", "reason": reason}
            q = self._question_from(obj)
            if q and action not in ("end", "stop", "finish", "done"):
                return {"ok": True, "action": "ask", "question": q[:200]}

        # 2) JSON 被截断 / 模型只写了半截：用正则把 question/content 拽出来。
        m = re.search(
            r'"(?:question|content)"\s*:\s*"((?:[^"\\]|\\.)*)"', text, re.S
        )
        if m:
            try:
                q = json.loads('"' + m.group(1) + '"').strip()
            except ValueError:
                q = m.group(1).strip()
            if q:
                return {"ok": True, "action": "ask", "question": q[:200]}
        # 1b) JSON 被截断，但 action=end 已经写出来了。
        if re.search(r'"action"\s*:\s*"(?:end|stop|finish|done)"', text):
            return {"ok": True, "action": "end", "reason": ""}

        # 2b) 连引号都没闭合（被 max_tokens 截断）：抓到文本末尾为止。
        m = re.search(r'"(?:question|content)"\s*:\s*"([^"]+)', text, re.S)
        if m and m.group(1).strip():
            return {"ok": True, "action": "ask", "question": m.group(1).strip()[:200]}

        # 3) 没有 JSON：从末尾往前挑最像问题的一句，避免把分析过程展示出来。
        lines = [ln.strip() for ln in text.strip().splitlines() if ln.strip()]
        cands: list[str] = []
        for ln in lines:
            ln = re.sub(r"^(面试官|问题)[:：]\s*", "", ln).strip()
            # 行尾挂着没解析成功的 JSON 碎片时，把碎片削掉再判断。
            ln = re.sub(r"\s*[\{\[].*$", "", ln).strip()
            if ln:
                cands.append(ln)
        for ln in reversed(cands):
            if ln.endswith(("?", "？")):
                return {"ok": True, "action": "ask", "question": ln[:200]}
        _heads = ("请", "你", "说说", "谈谈", "解释", "比较", "举例", "描述",
                  "分析", "如何", "为什么", "怎么", "哪", "是否")
        for ln in reversed(cands):
            if len(ln) <= 80 and (
                ln.startswith(_heads) or ln.endswith(("吗", "呢"))
            ):
                return {"ok": True, "action": "ask", "question": ln[:200]}
        for ln in reversed(cands):
            if len(ln) <= 40:
                return {"ok": True, "action": "ask", "question": ln[:200]}
        # 4) 实在挑不出来：宁可报错重试，也不把分析原文漏给用户。
        return {"ok": False, "error": "模型没有返回有效问题，请重试"}

    def run(self, payload: dict[str, Any]) -> dict[str, Any]:
        history = payload.get("history") or []
        llm = self.require_llm()
        prompt = self.build_prompt(payload)
        # 一轮只要一句问题（≤40 字），给 max_tokens 封顶：推理型端点可能先想很久，
        # 不封顶就会把额度全花在思考上，用户干等。
        text = llm.complete(prompt, max_tokens=400).strip()
        res = self.parse(text, len(history))
        if res.get("action") == "ask":
            self.log("追问一层", topic_id=payload.get("topic_id"), depth=len(history))
        return res

    def _topic_name(self, topic_id: str | None) -> str:
        if not topic_id:
            return ""
        try:
            with self.session() as s:
                topic = s.get(Topic, topic_id)
                return (topic.name if topic else "") or ""
        except Exception:  # noqa: BLE001 - 查不到就退回「该领域」
            return ""

    def _material(self, history: list[dict], topic_id: str | None, limit: int = 4) -> str:
        """按最近一轮对话检索本主题的资料原文（检索失败就当作没资料，不影响面试继续）。"""
        if not topic_id:
            return "（用户没有指定主题，按你的领域常识提问）"
        query = ""
        for h in reversed(history or []):
            if (h.get("content") or "").strip():
                query = h["content"].strip()
                break
        if not query:
            return "（用户还没有开口，先提第一个问题）"
        try:
            with self.session() as s:
                hits = hybrid.search(s, query, topic_id=topic_id, limit=limit)
        except Exception:  # noqa: BLE001
            return "（资料检索不可用，按你的领域常识提问）"
        if not hits:
            return "（资料库里没有相关内容，按你的领域常识提问）"
        # 每轮都塞 6 段×600 字，输入 token 很大、首字更慢；只留最相关的 4 段，
        # 面试官提问用不到整页原文。
        return "\n".join(f"- ({h.get('locator') or ''}) {h.get('text', '')[:400]}" for h in hits)

    @staticmethod
    def _fmt(history: list[dict]) -> str:
        return "\n".join(
            f"{h.get('role', 'user')}: {h.get('content', '')}" for h in history[-10:]
        )
