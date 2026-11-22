"""混合检索 + 引用校验。

v1 只做 BM25（SQLite FTS5 / MySQL FULLTEXT），向量位留着没接：
  - 通道一：全文检索（现在就有）
  - 通道二：向量（后续接 sqlite-vec / pgvector，RRF 融合函数已预留）

引用校验器是抗幻觉的底线（文档 5.5）：passage 存在？quote 是原文子串？
observed 真的有直接证据？
"""

from __future__ import annotations

import re
from typing import Any

from sqlalchemy import text as sa_text

from ..db.models import Passage
from ..textnorm import cjk_bigrams, space_cjk


# --------------------------------------------------------------------------
# 索引
# --------------------------------------------------------------------------


def index_passage(session, passage: Passage) -> None:
    """把一个段落写进全文索引。SQLite 用 FTS5 虚表，MySQL 靠真实列上的 FULLTEXT。"""
    if _dialect(session) == "mysql":
        return  # FULLTEXT 索引跟着 passage 表，无需单独维护
    session.execute(
        sa_text("DELETE FROM passage_fts WHERE passage_id = :pid"),
        {"pid": passage.id},
    )
    session.execute(
        sa_text(
            "INSERT INTO passage_fts (passage_id, source_id, text) "
            "VALUES (:pid, :sid, :t)"
        ),
        # 汉字逐字加空格：否则整段中文在 unicode61 下是单个 token，查不到
        {"pid": passage.id, "sid": passage.source_id, "t": space_cjk(passage.text or "")},
    )


def drop_source_index(session, source_id: str) -> None:
    if _dialect(session) == "mysql":
        return
    session.execute(
        sa_text("DELETE FROM passage_fts WHERE source_id = :sid"), {"sid": source_id}
    )


# --------------------------------------------------------------------------
# 检索
# --------------------------------------------------------------------------


def _dialect(session) -> str:
    return session.get_bind().dialect.name


def _fts_query(q: str, op: str = "AND") -> str:
    """把用户输入转成 FTS5 MATCH 表达式：分词 + 引号转义。

    中文查询（"VLA 和 WAM 的分歧"）里常混着语料中没有的字，全 AND 会一条都
    命不中，所以调用方先试 AND、无结果再退化成 OR，靠 bm25 排序挑相关的。
    """
    terms = [t for t in re.split(r"\s+", (q or "").strip()) if t]
    if not terms:
        return ""
    # 与索引侧一致地拆汉字：每个词变成「按原顺序排列的字 token」短语，
    # 既能命中连续中文，也不会像单字 OR 那样把无关段落全捞进来。
    safe = [
        '"' + space_cjk(t).replace('"', '""') + '"' for t in terms[:12]
    ]
    return f" {op} ".join(safe)


def search(session, query: str, topic_id: str | None = None, limit: int = 20) -> list[dict[str, Any]]:
    """返回 [{passage_id, source_id, locator, text, score}]，score 越大越相关。

    **必须带 topic_id**：资料按主题隔离，检索结果只能来自本主题的资料。
    这里以前收了 topic_id 却没用，等于全局检索 —— 别的主题、甚至别的账号的
    段落都会被当成本主题的证据塞进 prompt。没有 topic_id 就返回空，
    宁可"检索不到"，也不能串味。
    """
    if not query or not query.strip() or not topic_id:
        return []
    dialect = _dialect(session)

    if dialect == "sqlite":
        # 先 AND（精确），无结果再 OR（宽松），都空才走 LIKE 兜底。
        # 与 source 表 join，把结果限制在本主题的资料下。
        for op in ("AND", "OR"):
            try:
                rows = session.execute(
                    sa_text(
                        "SELECT passage_fts.passage_id, bm25(passage_fts) AS score "
                        "FROM passage_fts JOIN source src ON src.id = passage_fts.source_id "
                        "WHERE passage_fts MATCH :q AND src.topic_id = :tid "
                        "ORDER BY score LIMIT :lim"
                    ),
                    {"q": _fts_query(query, op), "tid": topic_id, "lim": limit},
                ).all()
            except Exception:  # noqa: BLE001 - 索引不可用 → 走下面兜底
                rows = []
            if rows:
                return _hydrate(session, [(r[0], -float(r[1] or 0)) for r in rows])

    if dialect == "mysql":
        try:
            rows = session.execute(
                sa_text(
                    "SELECT passage.id, MATCH(text) AGAINST (:q IN NATURAL LANGUAGE MODE) AS score "
                    "FROM passage JOIN source src ON src.id = passage.source_id "
                    "WHERE MATCH(text) AGAINST (:q IN NATURAL LANGUAGE MODE) "
                    "AND src.topic_id = :tid "
                    "ORDER BY score DESC LIMIT :lim"
                ),
                {"q": query, "tid": topic_id, "lim": limit},
            ).all()
            if rows:
                return _hydrate(session, [(r[0], float(r[1] or 0)) for r in rows])
        except Exception:  # noqa: BLE001
            pass

    return _like_search(session, query, topic_id, limit)


def _like_search(session, query: str, topic_id: str, limit: int) -> list[dict[str, Any]]:
    """最后的兜底：没有 FTS 也能用，同样限定在本主题的资料里。"""
    terms = [t for t in re.split(r"\s+", query.strip()) if t][:5]
    if not terms:
        return []
    params: dict[str, Any] = {"tid": topic_id}
    # 中文按二元组 OR：整句当子串要求原文一字不差，实际几乎不可能命中
    grams = cjk_bigrams(query)[:6]
    likes: list[str] = []
    if grams:
        ors = []
        for i, g in enumerate(grams):
            key = f"g{i}"
            params[key] = f"%{g}%"
            ors.append(f"passage.text LIKE :{key}")
        likes.append("(" + " OR ".join(ors) + ")")
    for i, t in enumerate(terms):
        if any(ord(ch) > 0x2E80 for ch in t):
            continue  # 含中文的词已由二元组覆盖，避免整串 AND 把结果清零
        key = f"t{i}"
        params[key] = f"%{t}%"
        likes.append(f"passage.text LIKE :{key}")
    if not likes:
        return []
    where = " AND ".join(likes)
    rows = session.execute(
        sa_text(
            f"SELECT passage.id FROM passage JOIN source src ON src.id = passage.source_id "
            f"WHERE {where} AND src.topic_id = :tid LIMIT {int(limit)}"
        ),
        params,
    ).all()
    return _hydrate(session, [(r[0], 1.0) for r in rows])


def _hydrate(session, pairs: list[tuple[str, float]]) -> list[dict[str, Any]]:
    if not pairs:
        return []
    ids = [p[0] for p in pairs]
    score_map = dict(pairs)
    passages = {
        p.id: p for p in session.query(Passage).filter(Passage.id.in_(ids)).all()
    }
    out: list[dict[str, Any]] = []
    for pid in ids:  # 保序
        p = passages.get(pid)
        if not p:
            continue
        out.append(
            {
                "passage_id": p.id,
                "source_id": p.source_id,
                "locator": p.locator,
                "text": p.text,
                "score": score_map.get(pid, 0.0),
            }
        )
    return out


# --------------------------------------------------------------------------
# 引用校验器（文档 5.5）
# --------------------------------------------------------------------------


def normalize(s: str) -> str:
    """空白归一化后比较，容忍换行 / 多空格 / 全角半角空格差异。"""
    return re.sub(r"\s+", "", s or "").replace("\u3000", "")


def verify_quote(passage_text: str, quote: str) -> bool:
    if not quote:
        return False
    return normalize(quote) in normalize(passage_text)
