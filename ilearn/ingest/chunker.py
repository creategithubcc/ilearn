"""分块。

原则：按段落边界切，宁可少切也不要把一段话劈成两半 —— 引用校验要拿
chunk 当"段落"用，切碎了引文就对不上原文了。
"""

from __future__ import annotations

import re

# 中文 800 字一段：再大就失去"能点回原文"的精度，再小则丢上下文
TARGET_CHARS = 800
OVERLAP_CHARS = 100


def split_paragraphs(text: str) -> list[str]:
    parts = re.split(r"\n\s*\n", text or "")
    return [p.strip() for p in parts if p.strip()]


def chunk_text(text: str, target: int = TARGET_CHARS, overlap: int = OVERLAP_CHARS) -> list[str]:
    """先按段落合并到接近 target，超长段再硬切。"""
    paras = split_paragraphs(text)
    if not paras:
        return []

    chunks: list[str] = []
    buf = ""
    for para in paras:
        if len(para) > target:
            if buf:
                chunks.append(buf)
                buf = ""
            start = 0
            while start < len(para):
                chunks.append(para[start : start + target])
                start += max(1, target - overlap)
            continue
        if len(buf) + len(para) + 2 > target and buf:
            chunks.append(buf)
            buf = para
        else:
            buf = f"{buf}\n\n{para}" if buf else para
    if buf:
        chunks.append(buf)
    return chunks


def approx_tokens(text: str) -> int:
    """中英混排的粗估：中文按字，英文按 4 字符一词。"""
    cn = len(re.findall(r"[\u4e00-\u9fff]", text))
    # \u82f1\u6587\u6309 4 \u5b57\u7b26 \u2248 1 token \u4f30\uff0c\u4e4b\u524d\u6309"\u8bcd\u6570"\u8ba1\uff08en // 1\uff09\u4e25\u91cd\u4f4e\u4f30\u957f\u5355\u8bcd
    en_chars = sum(len(m) for m in re.findall(r"[A-Za-z0-9]+", text))
    return cn + en_chars // 4 + 1


def locate(index: int, total: int) -> str:
    return f"chunk {index + 1}/{total}"
