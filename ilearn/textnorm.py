"""中日韩文本的检索归一化小工具。

FTS5 的 unicode61 分词器把一整段连续汉字当成**一个** token：
"VLA和WAM的分歧" 入库后，"分歧" 永远查不到。这里在索引和查询两侧都把
每个汉字拆成独立 token（字与字之间补空格），短语查询再按原顺序拼回去，
中文检索才真的能用。不依赖任何语料库/分词库，纯字符级处理。
"""

from __future__ import annotations

import re

# 常用汉字 + 扩展 A + 兼容区；日文假名也按字符切，效果同样成立
_CJK_RANGES = (
    ("㐀", "䶿"),
    ("一", "鿿"),
    ("豈", "﫿"),
    ("぀", "ヿ"),
)

_CJK_RE = re.compile(
    "[" + "".join(f"{lo}-{hi}" for lo, hi in _CJK_RANGES) + "]"
)
# 一段连续 CJK 字符
_CJK_RUN_RE = re.compile(
    "[" + "".join(f"{lo}-{hi}" for lo, hi in _CJK_RANGES) + "]+"
)


def is_cjk(ch: str) -> bool:
    return bool(ch) and bool(_CJK_RE.match(ch))


def space_cjk(text: str) -> str:
    """在相邻的两个 CJK 字符之间插入空格，让每个字成为独立 token。"""
    if not text:
        return ""
    out: list[str] = []
    prev_cjk = False
    for ch in text:
        cur = is_cjk(ch)
        if cur and prev_cjk:
            out.append(" ")
        out.append(ch)
        prev_cjk = cur
    return "".join(out)


def cjk_bigrams(text: str, limit: int = 8) -> list[str]:
    """抽取汉字二元组，用于 LIKE 兜底（不依赖分词器）。

    "统计陷阱" → 统计 / 计陷 / 陷阱。单字 CJK 段原样保留。
    """
    grams: list[str] = []
    seen: set[str] = set()
    for run in _CJK_RUN_RE.findall(text or ""):
        if len(run) == 1:
            pairs = [run]
        else:
            pairs = [run[i : i + 2] for i in range(len(run) - 1)]
        for g in pairs:
            if g not in seen:
                seen.add(g)
                grams.append(g)
                if len(grams) >= limit:
                    return grams
    return grams
