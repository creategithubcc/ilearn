"""mainagent —— 人机接口、模式路由、写 hint。

不亲自研究，只翻译意图：判断用户这条消息该进 tutor（问）/ examiner（考）/
interviewer（面试），并把结果翻译成人能读的产物。
"""

from __future__ import annotations

from typing import Any

from ..llm import prompts
from .base import Agent


class MainAgent(Agent):
    name = "mainagent"
    display = "主控"
    duty = "人机接口、模式路由、写 hint；不亲自研究"

    def run(self, payload: dict[str, Any]) -> dict[str, Any]:
        return {"ok": True, "route": self.route(payload.get("message", ""))}

    @staticmethod
    def route(message: str) -> str:
        """模式路由：不靠模型猜，靠显式关键词 + 兜底深讲。"""
        m = (message or "").strip()
        low = m.lower()
        if low.startswith("/quick") or m.startswith("快问"):
            return "quick"
        if low.startswith("/quiz") or m.startswith("出题") or m.startswith("考我"):
            return "quiz"
        if low.startswith("/interview") or m.startswith("面试"):
            return "interview"
        if low.startswith("/review") or m.startswith("复习"):
            return "review"
        if len(m) <= 30 and m.endswith("？") or len(m) <= 30 and m.endswith("?"):
            return "quick"
        return "deep"

    def detect_topic(self, message: str) -> dict[str, Any] | None:
        """这条消息是不是在提出一个学习领域？是则返回 {name, goal}，否则 None。

        只在**没有选中主题**时调用，选了主题就别浪费这一次调用。
        主题名由模型从用户的话里抽 —— 任何领域都行，不做领域白名单。
        """
        m = (message or "").strip()
        llm = self.ctx.llm
        if not m or len(m) > 100 or llm is None:
            return None
        if getattr(llm, "name", "") != "openai":
            return None

        data = llm.complete_json(
            prompts.build("P27_topic_intent", message=m, json_mode=True), default=None
        )
        if not isinstance(data, dict) or not data.get("is_topic"):
            return None
        name = str(data.get("topic") or "").strip()
        if len(name) < 2 or len(name) > 30:
            return None
        goal = str(data.get("goal") or "general").strip()
        if goal not in prompts.goal_codes():
            goal = prompts.DEFAULT_GOAL
        return {"name": name, "goal": goal, "reason": str(data.get("reason") or "")}
