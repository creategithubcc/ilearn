"""extractor —— 从段落抽 claim + evidence。

只写材料里真实出现的；没有原文支撑就不输出（文档 P2）。
"""

from __future__ import annotations

from typing import Any

from ..db.base import new_id
from ..db.models import Claim, Evidence, Passage, Source
from ..llm import prompts
from ..retrieval import hybrid
from .base import Agent


class ExtractorAgent(Agent):
    name = "extractor"
    display = "主张抽取器"
    duty = "从段落抽 claim + evidence，只写材料里真实出现的"

    def run(self, payload: dict[str, Any]) -> dict[str, Any]:
        source_id = payload.get("source_id")
        limit = int(payload.get("limit", 5))
        if not source_id:
            return {"ok": False, "error": "缺少 source_id"}

        llm = self.require_llm()
        created = 0
        with self.session() as s:
            src = s.get(Source, source_id)
            topic_id = src.topic_id if src else None
            passages = (
                s.query(Passage).filter(Passage.source_id == source_id).limit(limit).all()
            )
            for i, p in enumerate(passages):
                prompt = prompts.build("P2_extract", passage=p.text[:4000])
                raw = llm.complete_json(prompt, default=None)
                if not raw:
                    continue
                items = raw if isinstance(raw, list) else raw.get("claims", [])
                for item in items[:3]:
                    text = (item.get("claim") or "").strip()
                    if not text:
                        continue
                    claim = Claim(
                        id=new_id("clm"),
                        topic_id=topic_id,
                        text=text,
                        type=item.get("type", "fact"),
                        annotation=(
                            "observed"
                            if item.get("confidence") == "observed"
                            else "inferred"
                        ),
                        conditions=item.get("conditions", "") or "",
                        caveats=item.get("caveats", "") or "",
                        source_ids=[source_id],
                    )
                    s.add(claim)
                    s.flush()

                    quote = (item.get("evidence_quote") or "").strip()
                    ev = Evidence(
                        id=new_id("evd"),
                        claim_id=claim.id,
                        passage_id=p.id,
                        direction="supports",
                        quote=quote,
                    )
                    if not quote:
                        # 没有引文就没有「直接观察」：不能标 pass / observed，
                        # 否则「无引用不得标 observed」这条硬规则等于没有。
                        ev.verify_status = "unverified"
                        ev.verify_note = "无引文"
                        claim.annotation = "inferred"
                    else:
                        ok = hybrid.verify_quote(p.text or "", quote)
                        ev.verify_status = "pass" if ok else "mismatch"
                        if not ok:
                            ev.verify_note = "引文与原文不匹配"
                            # 引文对不上 → 结论不能算 observed
                            claim.annotation = "inferred"
                    s.add(ev)
                    created += 1
                # 分批落库：资料大时中途失败也不至于前功尽弃
                if (i + 1) % 5 == 0:
                    s.commit()
            s.commit()

        self.log(f"抽到 {created} 条 claim", topic_id=topic_id, claims=created)
        return {"ok": True, "source_id": source_id, "claims": created}
