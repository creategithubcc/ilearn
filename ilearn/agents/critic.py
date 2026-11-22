"""critic —— 证据审计、找矛盾、复核评分。

独立判断者：回答者不能自己宣布"这个结论很可靠"（文档 4.2 硬规则 2）。
只挑错和标强度，不写讲解。
"""

from __future__ import annotations

from typing import Any

from ..db.models import Claim, EvidenceLevel
from ..llm import prompts
from .base import Agent


class CriticAgent(Agent):
    name = "critic"
    display = "审计员"
    duty = "审计证据、找矛盾、复核评分；不写讲解"

    def run(self, payload: dict[str, Any]) -> dict[str, Any]:
        claim_id = payload.get("claim_id")
        if not claim_id:
            return {"ok": False, "error": "缺少 claim_id"}

        llm = self.require_llm()
        with self.session() as s:
            claim = s.get(Claim, claim_id)
            if claim is None:
                return {"ok": False, "error": f"claim 不存在：{claim_id}"}
            prompt = prompts.build("P5_audit", claim=claim.text, json_mode=True)
            data = llm.complete_json(prompt, default=None) or {}
            if data:
                status = data.get("status") or data.get("结论状态")
                if status in ("supported", "contested", "unsupported"):
                    claim.status = status
                level = data.get("evidence_level") or data.get("来源等级")
                if level in [e.value for e in EvidenceLevel]:
                    # claim 上没有 evidence_level 列，写进 caveats 前缀，UI 直接展示。
                    # 先剥掉旧前缀：同一 claim 重复审计时不能把前缀叠成一串。
                    import re as _re

                    base = _re.sub(r"^\[证据等级\s*E?\d*\]\s*", "", claim.caveats or "")
                    claim.caveats = f"[证据等级 {level}] {base}".strip()
                s.commit()
            self.log(f"审计 {claim_id} → {claim.status}", topic_id=claim.topic_id)
        return {"ok": True, "claim_id": claim_id, "status": claim.status}
