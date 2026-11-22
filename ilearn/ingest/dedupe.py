"""去重：文件级 SHA-256。

同一个文件重复上传 → 复用解析结果（文档 5.4）。
"""

from __future__ import annotations

from sqlalchemy import select

from ..db.models import Source, Topic


def find_source_by_hash(
    session, content_hash: str, user_id: str | None = None
) -> Source | None:
    """按内容哈希找已上传的资料。

    传 user_id 时只在自己的主题里找 —— 同一份内容别人先传过，不能因此
    把对方的 source_id / 主题暴露给当前账号。多本命中时取最新的一本。
    """
    if not content_hash:
        return None
    stmt = (
        select(Source)
        .join(Topic, Topic.id == Source.topic_id)
        .where(Source.content_hash == content_hash)
        .order_by(Source.created_at.desc())
        .limit(1)
    )
    if user_id:
        stmt = stmt.where(Topic.user_id == user_id)
    return session.scalar(stmt)
