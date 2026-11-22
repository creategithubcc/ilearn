"""Agent 基类。

上下文只给三样东西：配置、事件总线、LLM。
Agent 一律不 import flask —— 它们也能在 CLI / 测试里直接跑。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from ..config import Config
from ..db import session_scope
from ..engine.events import EventBus
from ..llm.client import LLMClient


@dataclass
class AgentContext:
    cfg: Config
    bus: EventBus
    llm: LLMClient | None = None
    extra: dict[str, Any] = field(default_factory=dict)


class Agent:
    """唯一职责写进 docstring，硬约束写在 run() 里。"""

    name: str = "agent"
    display: str = "Agent"
    duty: str = ""

    def __init__(self, ctx: AgentContext) -> None:
        self.ctx = ctx

    # ---------------- 工具 ----------------

    def log(self, message: str, level: str = "info", topic_id: str | None = None, **payload: Any):
        self.ctx.bus.publish(
            f"agent.{self.name}",
            message,
            actor=self.name,
            level=level,
            topic_id=topic_id,
            payload=payload or None,
        )

    @property
    def llm(self) -> LLMClient | None:
        return self.ctx.llm

    def require_llm(self) -> LLMClient:
        if self.ctx.llm is None:
            raise RuntimeError(f"{self.name} 需要 LLM，但上下文里没有")
        return self.ctx.llm

    def session(self):
        return session_scope()

    # ---------------- 契约 ----------------

    def run(self, payload: dict[str, Any]) -> dict[str, Any]:
        raise NotImplementedError

    def __repr__(self) -> str:  # pragma: no cover
        return f"<{self.__class__.__name__} {self.name}>"
