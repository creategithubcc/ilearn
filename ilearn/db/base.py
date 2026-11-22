"""ORM 基座：主键策略、时间字段、跨库类型兼容。"""

from __future__ import annotations

import datetime
import json
import uuid
from typing import Any

from sqlalchemy import DateTime, String, Text
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column
from sqlalchemy.types import TypeDecorator


class JSONText(TypeDecorator):
    """跨库 JSON 列：底层一律 TEXT，读写侧统一 json.dumps / loads。

    之前用 `JSON().with_variant(Text(), "mysql")`：MySQL 分支只是普通 Text，
    写 Python dict 时 ORM 不走 JSON 序列化，落库成了 dict 的 repr，
    读回来是 str —— 所有 JSON 字段在 MySQL 上都是坏的（SQLite 正常，
    所以本机测不出来）。
    """

    impl = Text
    cache_ok = True

    def process_bind_param(self, value: Any, dialect) -> str | None:
        if value is None:
            return None
        if isinstance(value, str):
            return value
        return json.dumps(value, ensure_ascii=False)

    def process_result_value(self, value: Any, dialect) -> Any:
        if value is None or value == "":
            return None
        if not isinstance(value, str):
            return value
        try:
            return json.loads(value)
        except (TypeError, ValueError):
            # 历史坏数据（如老 MySQL 上的 dict repr）原样返回，不让整页 500
            return value

# 全部 String 都给长度，否则 MySQL 建表会报 "VARCHAR requires a length"
SHORT = 64
MID = 255
LONG = 1024


def new_id(prefix: str) -> str:
    """带前缀的可读主键：cpt_9f2c... ，便于在引用里直接看类型。"""
    return f"{prefix}_{uuid.uuid4().hex[:20]}"


def utcnow() -> datetime.datetime:
    """naive UTC —— SQLite / MySQL 都能无损存取，避免 tzinfo 往返告警。"""
    return datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)


class Base(DeclarativeBase):
    pass


class TimestampMixin:
    created_at: Mapped[datetime.datetime] = mapped_column(
        DateTime, default=utcnow, nullable=False
    )
    updated_at: Mapped[datetime.datetime] = mapped_column(
        DateTime, default=utcnow, onupdate=utcnow, nullable=False
    )


__all__ = [
    "Base",
    "JSONText",
    "LONG",
    "MID",
    "SHORT",
    "String",
    "TimestampMixin",
    "new_id",
    "utcnow",
]
