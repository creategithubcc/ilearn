"""librarian —— 解析、分块、去重、全文完整性检查。

唯一职责：保证材料可用。不解释内容，不抽 claim。
"""

from __future__ import annotations

from typing import Any

from ..db.models import Passage, Source
from ..db.base import new_id
from ..ingest import chunker, parser
from ..retrieval import hybrid
from .base import Agent


class LibrarianAgent(Agent):
    name = "librarian"
    display = "资料管理员"
    duty = "解析、分块、去重、全文完整性检查；不解释内容"

    def run(self, payload: dict[str, Any]) -> dict[str, Any]:
        source_id = payload.get("source_id")
        if not source_id:
            return {"ok": False, "error": "缺少 source_id"}

        with self.session() as s:
            src = s.get(Source, source_id)
            if src is None:
                return {"ok": False, "error": f"source 不存在：{source_id}"}

            self.log(f"解析 {src.title or src.file_path}", topic_id=src.topic_id)
            res = parser.parse_file(src.file_path)
            src.parse_error = res.error
            src.full_text_status = res.full_text_status

            if res.full_text_status == "failed":
                s.commit()
                self.log(f"解析失败：{res.error}", level="error", topic_id=src.topic_id)
                return {"ok": False, "source_id": src.id, "error": res.error}

            # 重复上传同一文件 → 复用，先清旧段落
            hybrid.drop_source_index(s, src.id)
            s.query(Passage).filter(Passage.source_id == src.id).delete()
            s.flush()

            chunks = chunker.chunk_text(res.text)
            for i, text in enumerate(chunks):
                p = Passage(
                    id=new_id("psg"),
                    source_id=src.id,
                    locator=chunker.locate(i, len(chunks)),
                    text=text,
                    tokens=chunker.approx_tokens(text),
                )
                s.add(p)
                s.flush()
                hybrid.index_passage(s, p)

            if res.text:
                src.content_hash = src.content_hash or parser.sha256_of(src.file_path)
            s.commit()
            count = len(chunks)

        self.log(
            f"{src.title or src.id} → {count} 个段落",
            topic_id=getattr(src, "topic_id", None),
            passages=count,
        )
        return {
            "ok": True,
            "source_id": source_id,
            "passages": count,
            "full_text_status": res.full_text_status,
            "chars": len(res.text),
        }
