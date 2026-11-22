"""学习舱、今日计划、知识地图、诊断自报。"""

from __future__ import annotations

from datetime import timedelta

from flask import g, jsonify, request
from sqlalchemy import select

from ...db.base import new_id, utcnow
from ...db.models import (
    ChatMessage,
    Concept,
    Conversation,
    LearnerConcept,
    LearnerProfile,
    ReviewItem,
    Route,
    StudyProgress,
    Topic,
)
from ...engine import cas
from ...llm.client import RateLimitError
from .. import deps, limits, quota
from . import api_bp
from .cancel import is_cancelled

# 四档自报 → 掌握度初值 / 首次验证间隔（文档 6.2）
SELF_STATE_MASTERY = {0: 0.0, 1: 0.15, 2: 0.5, 3: 0.8}
SELF_STATE_INTERVAL = {0: 0.0, 1: 0.0, 2: 3.0, 3: 7.0}


# --------------------------------------------------------------------------
# 学习舱
# --------------------------------------------------------------------------


DEFAULT_FOLLOW_UPS = ["再讲细一点", "举个具体例子", "什么情况下不成立", "它和别的有什么区别"]


def _as_int(value, default: int) -> int:
    """宽松转 int：前端传 "3" / null / 乱码都不能让接口 500。"""
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return default


def _as_float(value, default: float) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


# --------------------------------------------------------------------------
# 学习舱会话：讲解与追问要能留存，切页面/刷新回来还在
# --------------------------------------------------------------------------


def _owned_conv(s, cid: str):
    """只取属于当前登录账号的会话，别人的一律当作不存在（404）。"""
    uid = g.get("uid", "")
    if not uid:
        return None
    return s.scalar(
        select(Conversation).where(
            Conversation.id == cid, Conversation.user_id == uid
        )
    )


def _owned_topic(s, topic_id: str, uid: str):
    """只取属于当前账号的主题；别人的 / 不存在的都当作无权。"""
    if not topic_id or not uid:
        return None
    return s.scalar(select(Topic).where(Topic.id == topic_id, Topic.user_id == uid))


def _owned_topic_ids(s, uid: str) -> list[str]:
    if not uid:
        return []
    return list(s.scalars(select(Topic.id).where(Topic.user_id == uid)).all())


def _study_conversation(s, topic_id: str, uid: str) -> Conversation:
    """每个主题一个学习舱会话（mode=study），按账号隔离，没有就建。"""
    conv = s.scalar(
        select(Conversation).where(
            Conversation.topic_id == topic_id,
            Conversation.mode == "study",
            Conversation.user_id == uid,
        )
    )
    if conv is None:
        topic = s.get(Topic, topic_id)
        conv = Conversation(
            id=new_id("cnv"),
            title=f"学习舱 · {topic.name if topic else '未命名'}",
            topic_id=topic_id,
            mode="study",
            user_id=uid,
        )
        s.add(conv)
        s.commit()
    return conv


def _get_progress(s, topic_id: str) -> StudyProgress | None:
    return s.scalar(
        select(StudyProgress).where(
            StudyProgress.user_id == g.get("uid", ""), StudyProgress.topic_id == topic_id
        )
    )


@api_bp.post("/study/session")
def study_session():
    """取（或建）当前主题的学习舱会话，返回已有消息 + 学到哪了。

    消息与进度都从库里来：刷新、切页面、换设备回来都接着上一次继续，
    不会每次进来都从头讲第一个术语。
    """
    data = request.get_json(silent=True) or {}
    topic_id = data.get("topic_id") or None
    if not topic_id:
        return jsonify({"ok": False, "error": "缺少 topic_id"}), 400
    uid = g.get("uid", "")
    with deps.db() as s:
        if _owned_topic(s, topic_id, uid) is None:
            return jsonify({"ok": False, "error": "无权访问该主题"}), 403
        conv = _study_conversation(s, topic_id, uid)
        msgs = s.scalars(
            select(ChatMessage)
            .where(ChatMessage.conversation_id == conv.id)
            .order_by(ChatMessage.created_at.asc())
        ).all()
        out = [
            {
                "role": m.role,
                "content": m.content or "",
                "mode": m.mode or "",
                "term": (m.meta_json or {}).get("term", "") or "",
                "truncated": bool((m.meta_json or {}).get("truncated")),
                "stopped": bool((m.meta_json or {}).get("stopped")),
                "created_at": m.created_at.isoformat() if m.created_at else None,
            }
            for m in msgs
        ]
        prog = _get_progress(s, topic_id)
        cid = conv.id
        cur_term = prog.cur_term if prog else ""
        done_terms = list(prog.done_terms or []) if prog else []
    return jsonify(
        {
            "ok": True,
            "conversation_id": cid,
            "messages": out,
            "cur_term": cur_term,
            "done_terms": done_terms,
        }
    )


@api_bp.post("/study/progress")
def study_progress_save():
    """存学习进度：当前术语 + 已讲过的术语列表。"""
    data = request.get_json(silent=True) or {}
    topic_id = data.get("topic_id") or None
    if not topic_id:
        return jsonify({"ok": False, "error": "缺少 topic_id"}), 400
    # 学习进度是只增不减的 JSON 数组：不限长度的话可以靠重复请求把库撑大
    done = [str(x)[:255] for x in (data.get("done_terms") or []) if str(x).strip()][:2000]
    with deps.db() as s:
        prog = _get_progress(s, topic_id)
        if prog is None:
            prog = StudyProgress(
                id=new_id("stp"), user_id=g.get("uid", ""), topic_id=topic_id
            )
            s.add(prog)
        if "cur_term" in data:
            prog.cur_term = str(data.get("cur_term") or "")[:255]
        if data.get("replace_done"):
            prog.done_terms = done
        elif done:
            merged = list(prog.done_terms or [])
            for x in done:
                if x not in merged:
                    merged.append(x)
            prog.done_terms = merged[:2000]
        if data.get("conversation_id"):
            cid = data["conversation_id"]
            if _owned_conv(s, cid) is None:
                return jsonify({"ok": False, "error": "会话不存在"}), 404
            prog.conversation_id = cid
        out = {"cur_term": prog.cur_term, "done_terms": list(prog.done_terms or [])}
    return jsonify({"ok": True, **out})


@api_bp.post("/study/message")
def study_message():
    """往学习舱会话里追加一条消息（用户提问或模型讲解）。

    term = 这条消息属于哪个术语，导出 MD 时按它分段。
    """
    data = request.get_json(silent=True) or {}
    cid = data.get("conversation_id")
    # 讲解正文可能比用户提问长，但也不能是「请求体多大就存多大」：
    # 这条会被当作历史继续喂给模型，等于给账本和上下文留了个无底洞。
    content = (data.get("content") or "").strip()[:20000]
    role = data.get("role") or "user"
    if not cid or not content:
        return jsonify({"ok": False, "error": "参数不全"}), 400
    meta = {"term": str(data.get("term") or "")[:255]} if data.get("term") else None
    with deps.db() as s:
        conv = _owned_conv(s, cid)
        if conv is None:
            return jsonify({"ok": False, "error": "会话不存在"}), 404
        s.add(
            ChatMessage(
                id=new_id("msg"),
                conversation_id=cid,
                role="assistant" if role == "assistant" else "user",
                content=content,
                mode=str(data.get("mode") or "study")[:32],
                meta_json=meta,
            )
        )
        conv.message_count = (conv.message_count or 0) + 1
        conv.last_message_at = utcnow()
        s.commit()
    return jsonify({"ok": True})


@api_bp.delete("/study/session")
def study_session_clear():
    """清空某个主题的学习舱记录（换一种学法时用它）：问答 + 进度一起清。"""
    data = request.get_json(silent=True) or {}
    topic_id = data.get("topic_id") or None
    if not topic_id:
        return jsonify({"ok": False, "error": "缺少 topic_id"}), 400
    with deps.db() as s:
        conv = s.scalar(
            select(Conversation).where(
                Conversation.topic_id == topic_id,
                Conversation.mode == "study",
                Conversation.user_id == g.get("uid", ""),
            )
        )
        if conv is not None:
            s.query(ChatMessage).filter(ChatMessage.conversation_id == conv.id).delete()
            conv.message_count = 0
        prog = _get_progress(s, topic_id)
        if prog is not None:
            s.delete(prog)
        s.commit()
    return jsonify({"ok": True})


@api_bp.get("/study/export")
def study_export():
    """导出学习舱问答为 Markdown：进度概览 + 按术语分段的完整问答。

    按术语分段靠 ChatMessage.meta_json.term（写入时前端带上当前术语）。
    """
    from urllib.parse import quote

    from flask import Response

    topic_id = request.args.get("topic_id") or None
    cid = request.args.get("conversation_id") or None
    if not topic_id and not cid:
        return jsonify({"ok": False, "error": "缺少 topic_id"}), 400

    with deps.db() as s:
        uid = g.get("uid", "")
        conv = _owned_conv(s, cid) if cid else None
        if conv is None and topic_id:
            conv = s.scalar(
                select(Conversation).where(
                    Conversation.topic_id == topic_id,
                    Conversation.mode == "study",
                    Conversation.user_id == uid,
                )
            )
        topic_id = topic_id or (conv.topic_id if conv else None)
        topic = s.get(Topic, topic_id) if topic_id else None
        msgs = (
            s.scalars(
                select(ChatMessage)
                .where(ChatMessage.conversation_id == conv.id)
                .order_by(ChatMessage.created_at.asc())
            ).all()
            if conv
            else []
        )
        concepts = (
            s.scalars(
                select(Concept)
                .where(Concept.topic_id == topic_id)
                .order_by(Concept.layer.asc(), Concept.centrality.desc())
            ).all()
            if topic_id
            else []
        )
        lcs = {
            lc.concept_id: lc
            for lc in s.scalars(
                select(LearnerConcept).where(LearnerConcept.user_id == uid)
            ).all()
        }
        prog = _get_progress(s, topic_id) if topic_id else None

    name = (conv.title if conv and conv.title else topic.name) if (conv or topic) else "未命名"
    if name.startswith("学习舱 · "):
        name = name[len("学习舱 · ") :]

    def mastery_of(cid_: str) -> float:
        lc = lcs.get(cid_)
        return float(lc.mastery) if lc else 0.0

    done_terms = list(prog.done_terms or []) if prog else []
    score = (
        round(sum(min(1.0, mastery_of(c.id)) for c in concepts) / len(concepts) * 100)
        if concepts
        else 0
    )
    mastered = [c for c in concepts if mastery_of(c.id) >= MASTERY_PASS]

    lines = [
        f"# 学习舱问答 · {name}",
        "",
        f"> 导出时间：{utcnow().strftime('%Y-%m-%d %H:%M')}",
        "",
        "## 学习进度",
        "",
        f"- 概念总数：{len(concepts)}",
        f"- 本次已讲术语：{len(done_terms)}",
        f"- 已掌握（≥{MASTERY_PASS}）：{len(mastered)}",
        f"- 专业度：{score}/100",
        "",
    ]
    if done_terms:
        lines += ["- 已讲术语：" + "、".join(done_terms), ""]

    # 按术语分段：同一术语的问答归到一节，术语变化就开新节
    sections: list[tuple[str, list]] = []
    cur_name: str | None = None  # None = 还没开第一节（首条消息 term 可能为空）
    for m in msgs:
        term = (m.meta_json or {}).get("term", "") or ""
        if cur_name is None or term != cur_name:
            cur_name = term
            sections.append((term, []))
        sections[-1][1].append(m)

    lines += ["## 问答记录", ""]
    if not msgs:
        lines += ["（暂无记录）", ""]
    for idx, (term, group) in enumerate(sections):
        title = f"{idx + 1}. {term}" if term else f"{idx + 1}. 自由问答"
        lines += [f"### {title}", ""]
        for m in group:
            who = "**问**" if m.role == "user" else "**答**"
            stamp = m.created_at.strftime("%H:%M") if m.created_at else ""
            lines.append(f"{who}{f'（{stamp}）' if stamp else ''}：{m.content or ''}")
            lines.append("")
        lines.append("---")
        lines.append("")

    md = "\n".join(lines).rstrip() + "\n"
    fname = f"学习舱问答-{name}.md"
    return Response(
        md,
        mimetype="text/markdown; charset=utf-8",
        headers={
            "Content-Disposition": "attachment; filename*=UTF-8''" + quote(fname),
        },
    )

# 每天时间预算 → 每天题量（用户指定：10 分钟 5 题 / 30 分钟 10 题 / 60 分钟 15 题）
DAILY_QUESTIONS = {10: 5, 30: 10, 60: 15}
# 一个概念配几道题
QUESTIONS_PER_CONCEPT = 3
# 掌握到多少算"过关"
MASTERY_PASS = 0.8


def _budget_minutes(topic_id: str | None, fallback: int = 30) -> int:
    """时间预算：问卷里选的那个（learner_profile.time_budget）。"""
    if not topic_id:
        return fallback
    with deps.db() as s:
        prof = s.scalar(
            select(LearnerProfile).where(
                LearnerProfile.user_id == g.get("uid", ""),
                LearnerProfile.topic_id == topic_id,
            )
        )
        return int(prof.time_budget) if prof and prof.time_budget else fallback


@api_bp.get("/plan")
def study_plan():
    """课程计划：把主题的概念按「天」排好 —— 第一层 = 第一天。

    - 每天题量按时间预算：10 分钟 5 题 / 30 分钟 10 题 / 60 分钟 15 题
    - 每天能学的概念数 = 题量 ÷ 每概念 3 题
    - 学得越多（掌握度上去），剩余天数越少 —— 天数按"还没掌握的概念"算
    - 100 分制：所有概念的平均掌握度 × 100，即"专业度得分"
    - 懒加载：只排概念，题目和讲解等学到那天再生成
    """
    topic_id = request.args.get("topic_id") or None
    if not topic_id:
        return jsonify({"ok": False, "error": "缺少 topic_id"}), 400
    minutes = request.args.get("minutes", type=int) or _budget_minutes(topic_id)
    daily_q = DAILY_QUESTIONS.get(minutes, DAILY_QUESTIONS[30])
    per_day = max(1, daily_q // QUESTIONS_PER_CONCEPT)

    uid = g.get("uid", "")
    with deps.db() as s:
        if _owned_topic(s, topic_id, uid) is None:
            return jsonify({"ok": False, "error": "无权访问该主题"}), 403
        concepts = (
            s.scalars(
                select(Concept)
                .where(Concept.topic_id == topic_id)
                .order_by(Concept.layer.asc(), Concept.centrality.desc())
                .limit(300)
            ).all()
        )
        lcs = {
            lc.concept_id: lc
            for lc in s.scalars(
                select(LearnerConcept).where(LearnerConcept.user_id == uid)
            ).all()
        }

    def mastery_of(c):
        lc = lcs.get(c.id)
        return float(lc.mastery) if lc else 0.0

    # 100 分制：平均掌握度
    score = round(sum(min(1.0, mastery_of(c)) for c in concepts) / len(concepts) * 100) if concepts else 0
    passed = [c for c in concepts if mastery_of(c) >= MASTERY_PASS]

    # 按层切天：第 1 层 = 第 1 天；一层概念多就占多天
    groups: dict[int, list] = {}
    for c in concepts:
        groups.setdefault(int(c.layer or 0), []).append(c)
    days: list[list] = []
    for layer in sorted(groups):
        chunk = groups[layer]
        for i in range(0, len(chunk), per_day):
            days.append(chunk[i : i + per_day])

    def day_json(idx: int, chunk: list) -> dict:
        items = []
        for c in chunk:
            m = mastery_of(c)
            items.append(
                {
                    "id": c.id,
                    "name": c.name,
                    "one_line": c.one_line or "",
                    "mastery": round(m, 3),
                    "done": m >= MASTERY_PASS,
                    # 自报档位：前端据此标「补丁 / primer / 深讲 / 检验」，
                    # 让用户看得见自己那一档确实换了讲法。
                    "self_state": (
                        lcs[c.id].self_state if c.id in lcs else None
                    ),
                }
            )
        done = all(it["done"] for it in items)
        return {
            "day": idx + 1,
            "layer": int(chunk[0].layer or 0),
            "concepts": items,
            "questions": len(items) * QUESTIONS_PER_CONCEPT,
            "done": done,
        }

    day_list = [day_json(i, ch) for i, ch in enumerate(days)]
    remaining = [d for d in day_list if not d["done"]]
    today = remaining[0] if remaining else (day_list[-1] if day_list else None)

    return jsonify(
        {
            "ok": True,
            "minutes": minutes,
            "daily_questions": daily_q,
            "per_day_concepts": per_day,
            "total_days": len(day_list),
            "remaining_days": len(remaining),
            "score": score,
            "mastered": len(passed),
            "concepts": len(concepts),
            "days": day_list,
            "today": today,
        }
    )


@api_bp.post("/chat")
def chat():
    """对话走同步路径，不进后台队列（文档 5.1：用户对话不等排队）。"""
    data = request.get_json(silent=True) or {}
    # 额度按「次」算，输入必须截断，否则一次超长提问能顶很多次调用
    message = (data.get("message") or "").strip()[: limits.MAX_INPUT_CHARS]
    if not message:
        return jsonify({"ok": False, "error": "消息为空"}), 400
    uid = g.get("uid", "")
    topic_id = data.get("topic_id") or None
    background = str(data.get("background") or "")[:2000]

    # 学习舱必须在已开启的主题里聊（#68）：没选主题就拒绝，让用户先去「学新主题」，
    # 想随便聊去「对话」页。此前这里会自动建主题 —— 聊什么都会长出一个主题，
    # 和「没新开主题就不允许开聊」正好相反。
    created = None
    if not topic_id:
        return jsonify(
            {
                "ok": False,
                "error": "学习舱需要先开启一个主题：去「学新主题」建一个，或在上方选择已有主题。",
                "need_topic": True,
            }
        ), 400

    # 意图分类本身也是一次 LLM 调用：放到主题校验之后，没主题的垃圾请求
    # 不会再白白烧一次调用；客户端显式传了 mode 就完全不用调。
    mode = str(data.get("mode") or deps.agent("mainagent").route(message))[:32]

    deps.bus().publish(
        "chat.received", f"[{mode}] {message[:60]}", actor="mainagent", topic_id=topic_id
    )

    if mode == "quiz":
        # 出题也是 LLM 调用，必须和 /api/practice 一样校验主题。
        if not topic_id:
            return jsonify({"ok": False, "error": "请先选择学习主题再出题"}), 400
        res = deps.agent("examiner").run(
            {
                "topic_id": topic_id,
                "type": data.get("type", "mcq"),
                "concept_id": data.get("concept_id"),
                "stem": data.get("stem", ""),
            }
        )
        return jsonify({"ok": True, "route": mode, "topic_created": created, **res})

    # 学习舱 = 带资料检索的回答（走 tutor.answer，它会检索本主题资料并给出处）。
    # 之前走 study_answer 完全不检索 —— 上传的资料对学习舱的回答毫无影响，等于白传。
    # history 是同一个术语内的多轮追问（"那 K 和 V 的关系是？"），必须带上前文，
    # 否则模型每轮都当新话题，追问得不到连贯答案。
    history = _clean_history(data.get("history"))
    topic_name = _topic_name(topic_id)
    bg = background or (f"当前学习主题是「{topic_name}」。" if topic_name else "")

    res = deps.agent("tutor").answer(
        question=message,
        topic_id=topic_id,
        mode=mode,
        background=bg,
        history=history,
        strict=True,
    )
    return jsonify({"ok": True, "route": mode, "topic_created": created, **res})


def _clean_history(raw) -> list[dict]:
    # 学习舱要的是"连贯的一门课"，不是一个词一个独立会话：
    # 前端会传来【前情要点（已讲术语摘要）+ 当前术语的多轮】，条数要多留一些。
    if not isinstance(raw, list):
        return []
    out = []
    for h in raw:
        if not isinstance(h, dict):
            continue
        text = (h.get("content") or "").strip()
        if not text:
            continue
        # 前端可控的历史同样要截断：40 条 × 每条不限长 = 一次额度灌爆输入
        out.append(
            {"role": h.get("role") or "user", "content": text[: limits.MAX_INPUT_CHARS]}
        )
    return out[-40:]


def _topic_name(topic_id: str | None) -> str:
    if not topic_id:
        return ""
    with deps.db() as s:
        t = s.get(Topic, topic_id)
        return t.name if t else ""


def self_state_for(topic_id: str | None, term: str, uid: str) -> int | None:
    """当前术语的自报档位（0-3），没自报过返回 None。

    前端讲课时只传术语名（term），所以按「主题 + 名字 + 本人」反查 ——
    四档自报要真影响讲法，学习舱就得知道这个人是哪一档。
    """
    term = (term or "").strip()
    if not topic_id or not term or not uid:
        return None
    with deps.db() as s:
        c = s.scalar(
            select(Concept).where(
                Concept.topic_id == topic_id, Concept.name == term
            )
        )
        if c is None:
            return None
        lc = s.scalar(
            select(LearnerConcept).where(
                LearnerConcept.concept_id == c.id,
                LearnerConcept.user_id == uid,
            )
        )
        return lc.self_state if lc is not None else None


@api_bp.post("/chat/stream")
def chat_stream():
    """学习舱流式对话：SSE 逐段输出，结束给 3 个「接着问」选项。

    前端用 fetch + ReadableStream 读（EventSource 只支持 GET）。
    事件：meta → data(delta…) → done（完整 answer + follow_ups）。
    """
    import json as _json
    import time as _time

    from flask import Response, current_app

    data = request.get_json(silent=True) or {}
    message = (data.get("message") or "").strip()[: limits.MAX_INPUT_CHARS]
    if not message:
        return jsonify({"ok": False, "error": "消息为空"}), 400
    uid = g.get("uid", "")

    rid = data.get("request_id") or ""
    conv_id = str(data.get("conversation_id") or "")
    term = str(data.get("term") or "")[:255]

    # 学习舱的问答改由服务端留存：前端在切页面时会被直接掐断，persist 根本来不及执行。
    # 只有本账号的 study 会话才写；不带这两个参数的调用方（对话页等）行为不变。
    if conv_id:
        with deps.db() as s:
            conv = s.get(Conversation, conv_id)
            if conv is None or conv.user_id != uid or conv.mode != "study":
                conv_id = ""

    # 学习舱只讲「当前主题」：没有主题就不许开聊。
    # 之前这里 topic_id 可以为空，于是学习舱退化成第二个通用聊天框 ——
    # 两类对话混在一起，既分不清归属，也让"系统学一门课"的定位失效。
    topic_id = data.get("topic_id") or None
    if not topic_id:
        return jsonify(
            {
                "ok": False,
                "error": "学习舱需要一个主题：先去「学新主题」新建，或在上方选择已有主题；"
                "想自由提问请用「对话」页",
                "need_topic": True,
            }
        ), 400
    with deps.db() as s:
        t = s.get(Topic, topic_id)
        if t is None or (t.user_id or "") != uid:
            return jsonify({"ok": False, "error": "无权访问该主题"}), 403

    mode = str(data.get("mode") or "deep")[:32]
    history = _clean_history(data.get("history"))
    topic_name = _topic_name(topic_id)

    tutor = deps.agent("tutor")
    messages = tutor.study_messages(
        question=message,
        history=history,
        mode=mode,
        topic_name=topic_name,
        topic_id=topic_id,
        # 讲法跟着自报走：没听过=补丁 / 听过讲不清=primer / 能讲清=深讲 /
        # 能应用=直接出案例题。取不到（没自报过）就按深讲处理。
        self_state=self_state_for(topic_id, term, uid),
    )
    try:
        llm = tutor.require_llm()
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 500

    app = current_app._get_current_object()

    # 单账号并发流上限：每条 SSE 都占一个 waitress 线程，开满会把全站拖死
    with deps.db() as s:
        exempt = quota.is_exempt(s, uid)
    slot = limits.acquire_llm_stream(uid, exempt=exempt)
    if slot is None:
        return limits.stream_busy_payload()

    def gen():
        started = _time.time()
        parts: list[str] = []
        err: str | None = None
        rate_limited = False
        stopped = False
        saved = False

        def persist_exchange(answer: str, *, truncated: bool = False) -> None:
            """把这一轮问答落到学习舱会话（user + assistant）。

            切页面 / 刷新会让 waitress 关闭生成器，前端 JS 已经没了；
            只有服务端在这里兜底，已生成的回答才不会丢。
            """
            nonlocal saved
            if saved or not conv_id:
                return
            saved = True
            meta = {"term": term, "truncated": bool(truncated), "stopped": bool(stopped)}
            try:
                with app.app_context():
                    with deps.db() as s:
                        conv = s.get(Conversation, conv_id)
                        if conv is None or conv.user_id != uid:
                            return
                        s.add(
                            ChatMessage(
                                id=new_id("msg"),
                                conversation_id=conv_id,
                                role="user",
                                content=message,
                                mode="study",
                                meta_json={"term": term} if term else None,
                            )
                        )
                        n = 1
                        if answer.strip():
                            s.add(
                                ChatMessage(
                                    id=new_id("msg"),
                                    conversation_id=conv_id,
                                    role="assistant",
                                    content=answer,
                                    mode="study",
                                    meta_json=meta,
                                )
                            )
                            n += 1
                        conv.message_count = (conv.message_count or 0) + n
                        conv.last_message_at = utcnow()
            except Exception as exc:  # noqa: BLE001 - 留存失败不能影响已发出的回答，但必须留痕
                app.logger.warning("学习舱问答落库失败（会话 %s）：%s", conv_id, exc)

        try:
            yield f"event: meta\ndata: {_json.dumps({'mode': mode, 'topic_name': topic_name}, ensure_ascii=False)}\n\n"
            for piece in llm.stream_chat(messages):
                # 前端点了「停止」：立刻收手，不再往下生成（省 token）
                if is_cancelled(rid, uid):
                    stopped = True
                    break
                parts.append(piece)
                yield f"data: {_json.dumps({'delta': piece}, ensure_ascii=False)}\n\n"
        except GeneratorExit:
            # 切页面 / 刷新：前端 JS 已销毁，只能由服务端把已生成的部分落库。
            # 绝不能在 finally 里 yield，否则会抛 RuntimeError: generator ignored GeneratorExit。
            # 模型调用账本由 llm 客户端在流结束时自行记录。
            partial = "".join(parts).strip()
            persist_exchange(partial, truncated=not stopped)
            return
        except Exception as exc:
            err = str(exc)
            rate_limited = isinstance(exc, RateLimitError)
        finally:
            # 流结束（正常/断连/异常）都释放并发名额；GeneratorExit 也会走到这里
            slot.release()

        full = "".join(parts) if not err else f"（模型调用失败：{err}）"
        # 流完再问一轮"接着问什么"，3 个可点的后续问题
        follow_ups: list[str] = []
        # 手动停止的就不再追问"接着问什么"了 —— 那又是一次模型调用
        if not err and not stopped and full.strip():
            try:
                from ...llm import prompts as _prompts

                got = llm.complete_json(
                    _prompts.build(
                        "P30_followup",
                        topic=topic_name or "该主题",
                        # 只喂前 400 字：够模型判断"接着该问什么"，省一大截输入 token
                        answer=full[:400],
                    ),
                    default=None,
                )
                if isinstance(got, dict):
                    follow_ups = [str(x).strip() for x in (got.get("follow_ups") or []) if str(x).strip()][:4]
            except Exception:  # noqa: BLE001 - 推荐问题失败不影响正文
                follow_ups = []
        # 固定 4 个：模型给少了就用兜底问题补齐，排版才整齐
        for extra in DEFAULT_FOLLOW_UPS:
            if len(follow_ups) >= 4:
                break
            if extra not in follow_ups:
                follow_ups.append(extra)
        if not follow_ups:
            follow_ups = DEFAULT_FOLLOW_UPS[:]
        elapsed = int((_time.time() - started) * 1000)
        # 落库 + 记账都放在 done 之前：客户端在 done 之后断开也不会丢记录；
        # 两步都包在 try 里，写库失败绝不能把已经生成好的回答吞掉。
        persist_exchange(full)
        try:
            with app.app_context():
                deps.bus().publish(
                    "chat.answered", f"[study/{mode}] {message[:40]}", actor="tutor", topic_id=topic_id
                )
        except Exception:  # noqa: BLE001 - 记账失败不影响用户拿到回答
            pass
        yield f"event: done\ndata: {_json.dumps({'answer': full, 'follow_ups': follow_ups, 'stopped': stopped, 'rate_limited': rate_limited, 'latency_ms': elapsed}, ensure_ascii=False)}\n\n"

    return Response(
        limits.guarded(gen(), slot),
        mimetype="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@api_bp.post("/teachback")
def teachback():
    """复述批改：对的 / 漏的 / 错的 + 一个追问。"""
    data = request.get_json(silent=True) or {}
    concept = (data.get("concept") or "").strip()[:200]
    answer = (data.get("answer") or "").strip()[: limits.MAX_INPUT_CHARS]
    if not answer:
        return jsonify({"ok": False, "error": "复述内容为空"}), 400
    return jsonify(deps.agent("tutor").teachback(concept, answer))


# --------------------------------------------------------------------------
# 今日
# --------------------------------------------------------------------------


@api_bp.get("/today")
def today():
    """今日计划：先复习到期项，再新学，最后输出；复习 ≤ 40%。"""
    minutes = request.args.get("minutes", 30, type=int)
    topic_id = request.args.get("topic_id") or None
    res = deps.agent("planner").run(
        {"topic_id": topic_id, "minutes": minutes, "user_id": g.get("uid", "")}
    )
    return jsonify(res)


# --------------------------------------------------------------------------
# 地图
# --------------------------------------------------------------------------


@api_bp.get("/map")
def knowledge_map():
    topic_id = request.args.get("topic_id") or None
    uid = g.get("uid", "")
    with deps.db() as s:
        if topic_id and _owned_topic(s, topic_id, uid) is None:
            return jsonify({"ok": False, "error": "无权访问该主题"}), 403
        topic = s.get(Topic, topic_id) if topic_id else None
        concepts = (
            s.scalars(
                select(Concept)
                .where(Concept.topic_id == topic_id)
                .order_by(Concept.layer.asc(), Concept.centrality.desc())
                .limit(200)
            ).all()
            if topic_id
            else []
        )
        lcs = {
            lc.concept_id: lc
            for lc in s.scalars(
                select(LearnerConcept).where(LearnerConcept.user_id == uid)
            ).all()
        }
        routes = (
            s.scalars(select(Route).where(Route.topic_id == topic_id).limit(20)).all()
            if topic_id
            else []
        )
        # 只有带着具体 topic_id 才统计「这个主题」的排队任务；无主题时不要暴露
        # 全站 queue 的聚合计数（那等于让任意登录用户窥探他人上传/建图活跃度）。
        pending_counts = cas.pending_counts(s, topic_id=topic_id) if topic_id else {}

    return jsonify(
        {
            "ok": True,
            "topic": {
                "id": topic.id if topic else None,
                "name": topic.name if topic else "",
                "has_map": bool(topic.map_json) if topic else False,
                "map_evidence_level": topic.map_evidence_level if topic else "E0",
            },
            "pending_map": pending_counts.get("map:open", 0) + pending_counts.get("map:running", 0),
            "routes": [
                {"id": r.id, "name": r.name, "core_claim": r.core_claim, "weakness": r.weakness}
                for r in routes
            ],
            "concepts": [
                {
                    "id": c.id,
                    "name": c.name,
                    "one_line": c.one_line,
                    "layer": c.layer,
                    "content_type": c.content_type,
                    "centrality": c.centrality,
                    "goal_relevance": c.goal_relevance,
                    "mastery": lcs[c.id].mastery if c.id in lcs else 0.0,
                    "self_state": lcs[c.id].self_state if c.id in lcs else None,
                    "verified": bool(lcs[c.id].verified) if c.id in lcs else False,
                    "why_it_matters": c.why_it_matters,
                    "verification_question": c.verification_question,
                    # 图谱要画依赖边： prerequisite → 本概念
                    "prerequisites": c.prerequisites or [],
                }
                for c in concepts
            ],
        }
    )


# --------------------------------------------------------------------------
# 概念（地图由 cartographer 生成；人工补充的走这里）
# --------------------------------------------------------------------------


@api_bp.get("/concepts")
def list_concepts():
    topic_id = request.args.get("topic_id") or None
    uid = g.get("uid", "")
    with deps.db() as s:
        if topic_id:
            if _owned_topic(s, topic_id, uid) is None:
                return jsonify({"ok": False, "error": "无权访问该主题"}), 403
            owned_ids = [topic_id]
        else:
            owned_ids = _owned_topic_ids(s, uid)
        rows = (
            s.scalars(
                select(Concept)
                .where(Concept.topic_id.in_(owned_ids))
                .order_by(Concept.layer.asc(), Concept.centrality.desc())
                .limit(200)
            ).all()
            if owned_ids
            else []
        )
    return jsonify(
        {
            "ok": True,
            "concepts": [
                {
                    "id": c.id,
                    "name": c.name,
                    "one_line": c.one_line,
                    "layer": c.layer,
                    "content_type": c.content_type,
                    "centrality": c.centrality,
                    "goal_relevance": c.goal_relevance,
                    "topic_id": c.topic_id,
                }
                for c in rows
            ],
        }
    )


@api_bp.get("/concepts/<concept_id>")
def concept_detail(concept_id: str):
    """单个概念的家底：信息 + 掌握度 + 题库覆盖 + 上次成绩。

    概念测验页一次拿全，不用拼三四个请求。
    """
    from ...db.models import Attempt, Question

    with deps.db() as s:
        c = s.get(Concept, concept_id)
        if c is None or _owned_topic(s, c.topic_id or "", g.get("uid", "")) is None:
            return jsonify({"ok": False, "error": "概念不存在"}), 404
        lc = s.scalar(
            select(LearnerConcept).where(
                LearnerConcept.concept_id == concept_id, LearnerConcept.user_id == g.get("uid", "")
            )
        )
        by_type: dict[str, int] = {}
        total = 0
        qids: list[str] = []
        for q in s.scalars(select(Question).where(Question.topic_id == c.topic_id)).all():
            if concept_id in (q.concept_ids or []):
                total += 1
                by_type[q.type] = by_type.get(q.type, 0) + 1
                qids.append(q.id)
        last = None
        if qids:
            a = s.scalar(
                select(Attempt)
                .where(
                    Attempt.question_id.in_(qids),
                    Attempt.user_id == g.get("uid", ""),
                )
                .order_by(Attempt.created_at.desc())
                .limit(1)
            )
            if a is not None:
                last = {
                    "score": a.score,
                    "level": a.level,
                    "feedback": a.feedback or "",
                    "missed": a.missed_criteria or [],
                    "wrong": a.wrong_criteria or [],
                    "created_at": a.created_at.isoformat() if a.created_at else None,
                }
        out = {
            "id": c.id,
            "name": c.name,
            "one_line": c.one_line or "",
            "why_it_matters": c.why_it_matters or "",
            "verification_question": c.verification_question or "",
            "layer": c.layer,
            "content_type": c.content_type,
            "topic_id": c.topic_id,
            "topic_name": (s.get(Topic, c.topic_id).name if c.topic_id else ""),
            "mastery": round(float(lc.mastery), 3) if lc else 0.0,
            "self_state": lc.self_state if lc else None,
            "verified": bool(lc.verified) if lc else False,
            "next_review": lc.next_review.isoformat() if lc and lc.next_review else None,
            "bank": {"total": total, "by_type": by_type},
            "last_attempt": last,
        }
    return jsonify({"ok": True, "concept": out})


@api_bp.post("/concepts")
def create_concept():
    """手工建概念。地图没生成（无 LLM）时，也能靠它先把练习跑起来。"""
    data = request.get_json(silent=True) or {}
    name = (data.get("name") or "").strip()
    if not name:
        return jsonify({"ok": False, "error": "请填概念名"}), 400
    topic_id = data.get("topic_id") or None
    with deps.db() as s:
        if topic_id and _owned_topic(s, topic_id, g.get("uid", "")) is None:
            return jsonify({"ok": False, "error": "无权访问该主题"}), 403
        c = Concept(
            id=new_id("cpt"),
            topic_id=topic_id,
            name=name,
            one_line=data.get("one_line", "") or "",
            why_it_matters=data.get("why_it_matters", "") or "",
            layer=_as_int(data.get("layer"), 0),
            content_type=data.get("content_type", "fact") or "fact",
            centrality=max(0.0, min(1.0, _as_float(data.get("centrality"), 0.5))),
            goal_relevance=data.get("goal_relevance", "must") or "must",
            verification_question=data.get("verification", "") or "",
        )
        s.add(c)
        s.commit()
        cid = c.id
    deps.bus().publish("concept.created", f"新建概念：{name}", actor="cartographer")
    return jsonify({"ok": True, "concept_id": cid})


# --------------------------------------------------------------------------
# 诊断自报（文档 6.2 四档）
# --------------------------------------------------------------------------


@api_bp.post("/diagnose")
def diagnose():
    """四档自报：0 没听过 / 1 听过讲不清 / 2 能讲清 / 3 能应用。

    自报给的是**掌握度初值**，不是结论 —— 之后要靠做题验证。
    已经验证过的概念不被自报覆盖（实测证据优先级更高）。
    """
    data = request.get_json(silent=True) or {}
    items = data.get("items") or []  # [{concept_id, self_state}]
    if not items:
        return jsonify({"ok": False, "error": "没有提交任何概念"}), 400

    written = 0
    result: list[dict] = []
    # 自报「能讲清 / 能应用」是最容易过度自信的两档：给了高掌握度却没人验证过。
    # 这里挑 2 个出验证题（文档 6.2：挑最容易过度自信的概念做 30 秒验证），
    # 由 /api/diagnose/verify 判分，答不上来就降档。
    calib_candidates: list[tuple[int, Concept]] = []
    uid = g.get("uid", "")
    with deps.db() as s:
        owned_ids = set(_owned_topic_ids(s, uid))
        for it in items:
            cid = str(it.get("concept_id") or "")
            if not cid:
                continue
            concept = s.get(Concept, cid)
            if concept is None or concept.topic_id not in owned_ids:
                continue  # 别人的概念一律忽略，不能覆盖其掌握度
            state = max(0, min(3, _as_int(it.get("self_state"), 0)))
            lc = s.scalar(
                select(LearnerConcept).where(
                    LearnerConcept.concept_id == cid,
                    LearnerConcept.user_id == uid,
                )
            )
            if lc is None:
                lc = LearnerConcept(id=new_id("lcp"), user_id=uid, concept_id=cid)
                s.add(lc)
                s.flush()
            lc.self_state = state
            lc.source = "self_report"
            if not lc.verified:
                lc.mastery = SELF_STATE_MASTERY[state]

            # 排进复习队列：能讲清的 3 天后再验，能应用的 7 天后再验
            days = SELF_STATE_INTERVAL[state]
            ri = s.scalar(
                select(ReviewItem).where(
                    ReviewItem.concept_id == cid,
                    ReviewItem.user_id == g.get("uid", ""),
                    ReviewItem.state == "active",
                )
            )
            if ri is None:
                ri = ReviewItem(id=new_id("rvi"), user_id=g.get("uid", ""), concept_id=cid)
                s.add(ri)
                s.flush()
            ri.interval_days = max(1.0, days)
            ri.due_at = utcnow() + timedelta(days=days)
            lc.next_review = ri.due_at
            lc.interval_days = ri.interval_days

            written += 1
            result.append(
                {
                    "concept_id": cid,
                    "self_state": state,
                    "mastery": round(lc.mastery, 3),
                    "due_in_days": days,
                }
            )
            if state >= 2 and (concept.verification_question or "").strip():
                calib_candidates.append((state, concept))
        s.commit()

    # 4 档里只挑「能应用」优先，其次「能讲清」，最多 2 个 —— 多了用户会烦，
    # 也烧 token（每道验证题要一次判分调用）。
    calib_candidates.sort(key=lambda x: -x[0])
    calibrate = [
        {
            "concept_id": c.id,
            "name": c.name,
            "question": c.verification_question,
            "self_state": st,
        }
        for st, c in calib_candidates[:2]
    ]

    deps.bus().publish("diagnose.saved", f"自报 {written} 个概念", actor="examiner")
    return jsonify(
        {"ok": True, "written": written, "items": result, "calibrate": calibrate}
    )


# 自报「能讲清 / 能应用」的校准：答不上来就降一档。
# 0.6 是"能讲出机制/边界"的门槛，低于它说明只是听过名词。
CALIBRATION_PASS = 0.6
DEMOTE = {3: 2, 2: 1, 1: 0, 0: 0}


@api_bp.post("/diagnose/verify")
def diagnose_verify():
    """校准自报：对 2/3 档给一道验证题，让用户用自己的话答，判分后降档。

    这是"能应用"不再免费通行证的唯一出口 —— 否则自报一档就是免修，
    整个掌握度体系从第一秒起就是自欺欺人。
    """
    data = request.get_json(silent=True) or {}
    items = data.get("items") or []
    if not items:
        return jsonify({"ok": False, "error": "没有提交任何验证"}), 400

    uid = g.get("uid", "")
    with deps.db() as s:
        owned_ids = set(_owned_topic_ids(s, uid))
        # 先把要判的东西取出来：判分要调模型（最长 120s），
        # 不能把 SQLite 写事务一直开着，否则后台引擎会 "database is locked"。
        pending: list[tuple[str, str, str, str, int]] = []
        for it in items:
            cid = str(it.get("concept_id") or "")
            if not cid:
                continue
            concept = s.get(Concept, cid)
            if concept is None or concept.topic_id not in owned_ids:
                continue  # 别人的概念不判、不改
            state = max(0, min(3, _as_int(it.get("self_state"), 2)))
            question = str(it.get("question") or concept.verification_question or "").strip()
            answer = str(it.get("answer") or "").strip()[:1200]
            pending.append((cid, concept.name, question, answer, state))

    if not pending:
        return jsonify({"ok": False, "error": "没有可验证的概念"}), 400

    try:
        llm = deps.agent("tutor").require_llm()
    except Exception:  # noqa: BLE001 - 没配模型时不能把自报也卡死
        llm = None

    judged: list[tuple[str, str, str, str, int, float, str]] = []
    for cid, name, question, answer, state in pending:
        score, feedback = 0.0, "没有作答，按未掌握计。"
        if answer:
            if llm is None:
                # 判不了就别乱降档：如实告诉用户这次没校准成功
                judged.append((cid, name, "", "", state, -1.0, "判分服务不可用，本次按自报算"))
                continue
            prompt = (
                f"你是严格的判卷人。概念：{name}\n验证问题：{question}\n"
                f"学习者自报这一档是 {'能应用' if state == 3 else '能讲清'}。\n"
                f"他的回答：{answer}\n\n"
                "只判断这段回答有没有真的讲出机制或边界（不是复述名词、不是空话套话、"
                "不是把问题重复一遍）。别看他自信不自信，只看内容对不对、够不够。\n"
                '只输出 JSON：{"score": 0到1之间的小数, "feedback": "一句话：他漏了什么或错在哪"}'
            )
            try:
                got = llm.complete_json(prompt, default=None)
            except Exception:  # noqa: BLE001
                got = None
            if isinstance(got, dict):
                try:
                    score = max(0.0, min(1.0, float(got.get("score", 0.0))))
                except (TypeError, ValueError):
                    score = 0.0
                feedback = str(got.get("feedback") or "").strip()[:200]
            else:
                score, feedback = 0.0, "判分结果读不出来，按未掌握计。"
        judged.append((cid, name, question, answer, state, score, feedback))

    results: list[dict] = []
    with deps.db() as s:
        for cid, name, _q, _a, state, score, feedback in judged:
            if score < 0:  # 判分不可用：不改档位
                results.append(
                    {
                        "concept_id": cid,
                        "name": name,
                        "score": None,
                        "passed": None,
                        "feedback": feedback,
                        "self_state": state,
                        "demoted": False,
                    }
                )
                continue
            passed = score >= CALIBRATION_PASS
            new_state = state if passed else DEMOTE.get(state, 0)
            if not passed:
                lc = s.scalar(
                    select(LearnerConcept).where(
                        LearnerConcept.concept_id == cid,
                        LearnerConcept.user_id == uid,
                    )
                )
                if lc is not None:
                    lc.self_state = new_state
                    lc.source = "self_report"
                    # 没通过验证就不能再拿"能应用"的掌握度
                    lc.mastery = SELF_STATE_MASTERY[new_state]
                    days = SELF_STATE_INTERVAL[new_state]
                    ri = s.scalar(
                        select(ReviewItem).where(
                            ReviewItem.concept_id == cid,
                            ReviewItem.user_id == uid,
                            ReviewItem.state == "active",
                        )
                    )
                    if ri is not None:
                        ri.interval_days = max(1.0, days)
                        ri.due_at = utcnow() + timedelta(days=days)
                    lc.next_review = utcnow() + timedelta(days=days)
            results.append(
                {
                    "concept_id": cid,
                    "name": name,
                    "score": round(score, 3),
                    "passed": passed,
                    "feedback": feedback,
                    "self_state": new_state,
                    "demoted": not passed,
                }
            )
        s.commit()

    demoted = sum(1 for r in results if r.get("demoted"))
    deps.bus().publish(
        "diagnose.verified",
        f"校准 {len(results)} 个，降档 {demoted} 个",
        actor="examiner",
    )
    return jsonify({"ok": True, "items": results, "demoted": demoted})
