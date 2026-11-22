"""出题与判分（文档 6.5 七种题型）。

分两条路：

1. **客观题**（单选 / 填空 / 判断 / 找错）→ 本地确定性判分，不经过模型。
   判分不该有随机性，否则掌握度就是噪声。
2. **主观题**（简答 / 案例 / 复述）→ LLM 按 rubric 判分（P8）；
   没接 LLM 时降级为关键词覆盖度，并且**明确标注 graded_by=local-fallback**，
   不假装是模型判的。

没接 LLM 时出题只出 teachback / open 这类"用自己的话讲"的题 ——
宁可少出，也不编造选项和答案（编出来的干扰项是假数据，会污染学习者图）。
"""

from __future__ import annotations

import json
import re
from typing import Any

from ..db.models import Concept
from ..llm import prompts

# 七种题型（文档 6.5）
QUESTION_TYPES = ("mcq", "cloze", "judge", "open", "spot_error", "case", "teachback")

TYPE_META: dict[str, dict[str, Any]] = {
    "mcq": {"label": "单选", "local": True, "prompt": "P11_mcq"},
    "cloze": {"label": "填空", "local": True, "prompt": "P12_cloze"},
    "judge": {"label": "判断+改错", "local": True, "prompt": "P13_judge"},
    "spot_error": {"label": "找错", "local": True, "prompt": "P14_spot_error"},
    "open": {"label": "简答", "local": False, "prompt": "P16_open"},
    "case": {"label": "案例", "local": False, "prompt": "P15_case"},
    "teachback": {"label": "复述", "local": False, "prompt": None},
}

# 题型必须匹配内容类型：拿单选题考"机制"是白考
TYPE_BY_CONTENT: dict[str, list[str]] = {
    "fact": ["mcq", "cloze", "judge"],
    "mechanism": ["open", "teachback", "mcq"],
    "comparison": ["mcq", "spot_error", "open"],
    "procedure": ["cloze", "case", "mcq"],
    "judgment": ["case", "spot_error", "open"],
    "expression": ["teachback", "open", "case"],
}

STOP = {"的", "了", "和", "与", "是", "在", "有", "一个", "这", "那", "它", "其", "对", "把"}


def pick_type(content_type: str, mastery: float = 0.0, seen: list[str] | None = None) -> str:
    """按内容类型 + 掌握度选题型，并避开已经考过的类型（同类型连对要衰减）。"""
    pool = TYPE_BY_CONTENT.get(content_type or "", ["mcq", "open"])
    if mastery < 0.3:
        # 还没学会就别考开放题，先确认记没记住
        narrowed = [t for t in pool if t in ("mcq", "cloze", "judge")]
        pool = narrowed or pool
    elif mastery > 0.75:
        narrowed = [t for t in pool if t in ("open", "teachback", "case", "spot_error")]
        pool = narrowed or pool
    unseen = [t for t in pool if t not in (seen or [])]
    return (unseen or pool)[0]


# --------------------------------------------------------------------------
# 出题
# --------------------------------------------------------------------------


def build_question(
    llm,
    concept: Concept,
    qtype: str,
    *,
    mastery: float = 0.0,
    misconceptions: list[str] | None = None,
) -> dict[str, Any]:
    """返回可直接写进 Question 的字段字典。"""
    meta = TYPE_META.get(qtype, TYPE_META["open"])
    tmpl = meta.get("prompt")
    if llm is not None and tmpl:
        data = llm.complete_json(
            prompts.build(
                tmpl,
                concept=concept.name,
                one_line=concept.one_line or "",
                mastery=f"{mastery:.2f}",
                misconceptions="；".join(misconceptions or []) or "（暂无记录）",
                domain=concept.why_it_matters or "该领域",
                json_mode=True,
            ),
            default=None,
        )
        if isinstance(data, dict) and (data.get("stem") or "").strip():
            return normalize_item(data, qtype)
    return fallback_question(concept, qtype)


def question_type_of(fields: dict[str, Any], requested: str) -> str:
    """fallback 会把题改成复述题 —— 题型必须跟着改，否则标签和内容对不上。"""
    return fields.get("type") or requested


def normalize_item(data: dict, qtype: str) -> dict[str, Any]:
    """把模型返回的 JSON 收敛成 Question 的字段。"""
    options = [o.get("text", "") if isinstance(o, dict) else str(o) for o in data.get("options") or []]
    key = data.get("answer")
    if qtype == "cloze":
        key = json.dumps(data.get("acceptable") or [key], ensure_ascii=False)
    elif qtype == "spot_error":
        key = json.dumps([e.get("at", "") for e in data.get("errors") or []], ensure_ascii=False)
    elif qtype == "judge":
        key = str(key or "false").lower()
    return {
        "stem": (data.get("stem") or "").strip(),
        "options": [o for o in options if o],
        "answer_key": key if key is not None else "",
        "criteria": data.get("criteria") or [],
        "misconception_targets": data.get("misconception_targets") or [],
        "generated_by": "llm",
    }


def fallback_question(concept: Concept, qtype: str) -> dict[str, Any]:
    """没接 LLM 时的兜底题：只问"用自己的话讲"，不编造选项。

    这样练习链路仍然能跑通（出题 → 作答 → 判分 → 更新掌握度），
    只是题目本身是通用的、判分是关键词覆盖度的粗判。
    """
    stem = concept.verification_question or (
        f"用自己的话解释：{concept.name}"
        + (f"（{concept.one_line}）" if concept.one_line else "")
        + "。说清它是什么、为什么重要、以及什么情况下不成立。"
    )
    # 没有模型时只能问"用自己的话讲"：问不了单选，因为选项得是真材料
    qtype = "teachback" if qtype in QUESTION_TYPES else "open"
    return {
        "type": qtype,
        "stem": stem,
        "options": [],
        "answer_key": "",
        "criteria": [
            {"id": "definition", "text": f"说清 {concept.name} 是什么", "required": True},
            {"id": "mechanism", "text": "说明它为什么成立 / 怎么工作", "required": False},
            {"id": "boundary", "text": "给出边界或反例", "required": False},
        ],
        "misconception_targets": [],
        "generated_by": "fallback",
    }


# --------------------------------------------------------------------------
# 批量出题的质量门禁
# --------------------------------------------------------------------------


def stem_key(stem: str) -> str:
    """题干指纹：去掉空白与标点，用于去重。"""
    return re.sub(r"[\s\W_]+", "", str(stem or "")).lower()


def validate_item(qtype: str, item: dict) -> str:
    """题库门禁：返回 "" 表示合格，否则返回不合格原因（会被丢掉并记进日志）。

    批量生成最怕模型偷懒：凑数选项、答案不在选项里、判据只剩一条。
    这些题一旦进库，就会拿假数据去更新掌握度 —— 宁可丢题。
    """
    stem = (item.get("stem") or "").strip()
    if len(stem) < 10:
        return "题干过短"
    if len(stem) > 1500:
        return "题干过长"

    if qtype == "mcq":
        opts = [o for o in (item.get("options") or []) if str(o).strip()]
        if len(opts) < 3:
            return "选项不足 3 个"
        if len(set(opts)) != len(opts):
            return "选项重复"
        answer = str(item.get("answer_key") or "").strip()
        if answer not in opts:
            return "正确答案不在选项里"
        return ""

    if qtype == "cloze":
        if "___" not in stem:
            return "没有挖空标记 ___"
        if not _as_list(item.get("answer_key")):
            return "缺少可接受答案"
        return ""

    if qtype == "judge":
        if str(item.get("answer_key") or "").strip().lower() != "false":
            return "判断题必须有硬伤（answer=false）"
        return ""

    if qtype == "spot_error":
        if len(_as_list(item.get("answer_key"))) < 2:
            return "错误点少于 2 处"
        return ""

    crit = [c for c in (item.get("criteria") or []) if (c.get("text") if isinstance(c, dict) else c)]
    if len(crit) < 2:
        return "判据少于 2 条（主观题没法判）"
    return ""


def _as_list(raw) -> list:
    if isinstance(raw, list):
        return [x for x in raw if str(x).strip()]
    try:
        parsed = json.loads(str(raw or ""))
    except (json.JSONDecodeError, TypeError):
        return [str(raw)] if str(raw or "").strip() else []
    return [x for x in parsed if str(x).strip()] if isinstance(parsed, list) else []


# --------------------------------------------------------------------------
# 判分
# --------------------------------------------------------------------------


def grade(llm, question, answer: str, criteria: list[Any] | None = None) -> dict[str, Any]:
    """criteria 来自 rubric 表（rubric → rubric_criterion），不挂在 question 上。"""
    meta = TYPE_META.get(question.type, TYPE_META["open"])
    answer = (answer or "").strip()

    if meta.get("local") and _has_key(question):
        return _grade_local(question, answer)

    if llm is not None:
        data = llm.complete_json(
            prompts.build(
                "P8_grade_open",
                stem=question.stem,
                criteria=_criteria_text(question, criteria),
                answer=answer,
                json_mode=True,
            ),
            default=None,
        )
        if isinstance(data, dict) and "score" in data:
            # 模型偶尔会给 2 / -0.5 / "0.8" 这类越界或非数字值，统一夹到 [0,1]，
            # 否则掌握度会被一次判分拉爆或直接 500。
            try:
                score = float(data.get("score") or 0.0)
            except (TypeError, ValueError):
                score = 0.0
            score = max(0.0, min(1.0, score))
            return {
                "score": score,
                "matched": data.get("matched") or [],
                "missed": data.get("missed") or [],
                "wrong": data.get("wrong") or [],
                "misconceptions": data.get("misconceptions") or [],
                "feedback": data.get("feedback") or "",
                "graded_by": "examiner",
            }
        data = None

    return _grade_keywords(question, answer, criteria)


def _has_key(q) -> bool:
    key = q.answer_key
    if isinstance(key, list):
        return bool([k for k in key if str(k).strip()])
    return bool(str(key or "").strip())


def _load_key(q) -> Any:
    """answer_key 可能是 JSON 数组（填空 / 找错），也可能是纯字符串。"""
    raw = q.answer_key
    if isinstance(raw, list):
        return raw
    raw = str(raw or "")
    try:
        parsed = json.loads(raw)
        return parsed
    except (json.JSONDecodeError, TypeError):
        return raw


def _grade_local(q, answer: str) -> dict[str, Any]:
    """客观题：确定性判分，不经过模型。"""
    key = _load_key(q)
    hit: list[str] = []
    missed: list[str] = []
    score = 0.0

    if q.type == "mcq":
        ok = _norm(answer) == _norm(str(key))
        score = 1.0 if ok else 0.0
        hit = [answer] if ok else []
        missed = [] if ok else [f"正确答案：{key}"]

    elif q.type == "cloze":
        acceptable = key if isinstance(key, list) else [key]
        ok = any(_norm(answer) == _norm(str(a)) for a in acceptable)
        # 容错：包含也算对（用户可能多写了字）
        if not ok:
            ok = any(str(a) and _norm(str(a)) in _norm(answer) for a in acceptable)
        score = 1.0 if ok else 0.0
        hit = [answer] if ok else []
        missed = [] if ok else [f"可接受答案：{' / '.join(str(a) for a in acceptable)}"]

    elif q.type == "judge":
        want = str(key).lower().startswith("t")
        got = _parse_bool(answer)
        if got is None:
            score, missed = 0.0, ["没有给出明确的对/错判断"]
        else:
            score = 1.0 if got == want else 0.0
            hit = ["判断正确"] if score == 1.0 else []
            if score == 0.0:
                missed = [f"正确答案：{'正确' if want else '错误'}"]

    elif q.type == "spot_error":
        errors = key if isinstance(key, list) else [key]
        errors = [e for e in errors if str(e).strip()]
        found = [e for e in errors if _norm(str(e))[:6] in _norm(answer)]
        score = (len(found) / len(errors)) if errors else 0.0
        hit = found
        missed = [e for e in errors if e not in found]

    return {
        "score": round(score, 3),
        "matched": hit,
        "missed": missed,
        "wrong": [] if score >= 0.6 else [answer[:120]],
        "misconceptions": [] if score >= 0.6 else (q.misconception_targets or []),
        "feedback": _local_feedback(score),
        "graded_by": "local",
    }


def _grade_keywords(q, answer: str, criteria: list[Any] | None = None) -> dict[str, Any]:
    """没接 LLM 时的粗判：按 rubric 判据做关键词覆盖度。

    诚实标注来源，UI 会提示"未接 LLM，本次为粗判" —— 不能假装是 rubric 判分。
    也因为这个判法很粗，examiner 会把它的证据权重打到 0.25，避免污染掌握度。
    """
    src = " ".join(
        (c.get("text", "") if isinstance(c, dict) else str(c)) for c in criteria or []
    ) or f"{q.stem} {q.answer_key or ''}"
    terms = [t for t in re.findall(r"[\u4e00-\u9fff]{2,4}|[A-Za-z]{3,}", src) if t not in STOP]
    terms = list(dict.fromkeys(terms))[:6]  # 只取 6 个，长题干会把命中率稀释成 0
    if not terms:
        return {
            "score": 0.0,
            "matched": [],
            "missed": [],
            "wrong": [],
            "misconceptions": [],
            "feedback": "无法自动判分（缺少判据）",
            "graded_by": "local-fallback",
        }

    hit = [t for t in terms if t.lower() in answer.lower()]
    score = min(1.0, len(hit) / len(terms))

    # 抄题干不算答对：和原题重合度过高就是复述，不是理解
    note = ""
    if answer and _overlap(answer, q.stem) > 0.6:
        score = min(score, 0.3)
        note = "（答案与题目高度重合，判为复述题干）"

    return {
        "score": round(score, 3),
        "matched": hit,
        "missed": [t for t in terms if t not in hit],
        "wrong": [],
        "misconceptions": [],
        "feedback": (
            f"未接 LLM，按判据关键词粗判：命中 {len(hit)}/{len(terms)}。"
            f"{note}接上模型后由 examiner 按 rubric 判分；本次对掌握度只按 25% 权重计。"
        ),
        "graded_by": "local-fallback",
    }


def _overlap(a: str, b: str) -> float:
    sa, sb = set(a), set(b)
    if not sa or not sb:
        return 0.0
    return len(sa & sb) / len(sb)


def _local_feedback(score: float) -> str:
    if score >= 1.0:
        return "答对了。"
    if score >= 0.6:
        return "部分答对，还有遗漏。"
    return "没答对。对照上面的正确答案，去「学习舱」把这个概念问明白再来复验。"


def _criteria_text(q, criteria: list[Any] | None = None) -> str:
    crit = criteria or []
    if not crit:
        return str(q.answer_key or "（无 rubric）")
    return "\n".join(
        f"- {c.get('id', '')}: {c.get('text', c) if isinstance(c, dict) else c}"
        for c in crit
    )


def _norm(s: str) -> str:
    return re.sub(r"\s+", "", str(s or "")).lower()


def _parse_bool(answer: str) -> bool | None:
    a = _norm(answer)
    if a.startswith(("true", "对", "正确", "yes", "是")):
        return True
    if a.startswith(("false", "错", "不对", "错误", "no", "否")):
        return False
    return None


def level_of(score: float) -> int:
    """0-3 档：与 rubric 的四个 level 对齐。"""
    if score >= 0.9:
        return 3
    if score >= 0.7:
        return 2
    if score >= 0.4:
        return 1
    return 0
