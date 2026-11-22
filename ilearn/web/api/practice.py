"""练习、模拟面试、报告。

判分与面试都走"先答再判"的路径：examiner 判分时不讲解，
interviewer 提问时不判分（文档 4.3 三角色分离）。
"""

from __future__ import annotations

import datetime
import hashlib
import random
import re
import threading

from flask import Response, current_app, g, jsonify, request
from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer
from sqlalchemy import func, select

from ...agents import bank as bank_mod
from ...db.base import new_id
from ...db.models import (
    Artifact,
    Attempt,
    Concept,
    InterviewSession,
    LearnerConcept,
    Question,
    ReviewItem,
    RubricCriterion,
    Topic,
)
from ...engine import cas, scheduler
from .. import deps, limits, quota
from . import api_bp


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


def _owned_topic_ids(s):
    """当前账号的主题 id 子查询：所有不带 topic_id 的列表接口都要用它收口。"""
    return select(Topic.id).where(Topic.user_id == g.get("uid", ""))


# 开场签发的短期凭据：用来确认「追问属于已付费的那一场面试」。
# 一场面试正常 6-12 轮，30 分钟足够；拿着一张票无限追问等于一次付费打穿。
INTERVIEW_TICKET_TTL = 1800
MAX_INTERVIEW_TURNS = 20

# 票是无状态的，轮次只能服务端记；单进程 waitress 下内存计数即可。
# 值用 [轮数, 最后使用时间]，超过 TTL 的条目在下次使用时顺带清掉。
_ticket_turns: dict[str, list[float]] = {}
_ticket_lock = threading.Lock()


def _interview_serializer() -> URLSafeTimedSerializer:
    return URLSafeTimedSerializer(current_app.config["SECRET_KEY"], salt="ilearn.interview")


def _valid_interview_ticket(ticket, uid: str) -> bool:
    if not ticket or not uid:
        return False
    try:
        data = _interview_serializer().loads(str(ticket), max_age=INTERVIEW_TICKET_TTL)
    except (BadSignature, SignatureExpired, TypeError, ValueError):
        return False
    return isinstance(data, dict) and data.get("uid") == uid


def _interview_history(raw, limit: int = 40) -> list[dict]:
    """前端历史只认 role / content：其它字段一律丢弃，条数和单条长度都封顶。"""
    out: list[dict] = []
    for h in (raw or [])[-limit:]:
        if not isinstance(h, dict):
            continue
        role = "assistant" if h.get("role") == "assistant" else "user"
        out.append({"role": role, "content": str(h.get("content") or "")[:4000]})
    return out


def _owned_interview(s, sid: str, uid: str):
    """只认自己名下的面试会话（别人的会话一律当不存在）。"""
    if not sid or not uid:
        return None
    row = s.get(InterviewSession, sid)
    return row if row is not None and row.user_id == uid else None


def _save_interview(app, sid: str, history: list[dict], status: str | None = None) -> None:
    """生成结束（含客户端断开后继续补完）时落库。

    用捕获的 app 手动 push 上下文：generator 被关闭时请求上下文可能已经失效。
    """
    if not sid:
        return
    try:
        with app.app_context(), deps.db() as s:
            row = s.get(InterviewSession, sid)
            if row is not None:
                prev = row.history or []
                # 切页/补问可能同时有两条链在写：只允许历史变长才覆盖，
                # 长度相同但内容不同说明是并发补生成，先落库的算数。
                if len(history) < len(prev):
                    return
                if len(history) == len(prev) and history != prev:
                    return
                row.history = history
                if status:
                    row.status = status
                s.commit()
    except Exception:  # noqa: BLE001 - 落库失败不能盖掉这一轮结果
        pass


def _claim_interview_turn(ticket: str) -> bool:
    """原子占用一轮追问名额；返回 False 表示这一场已经问够轮数。"""
    import time

    key = hashlib.sha256(str(ticket).encode("utf-8")).hexdigest()
    now = time.time()
    with _ticket_lock:
        if len(_ticket_turns) > 5000:  # 兜底防内存无限增长
            for k in [k for k, v in _ticket_turns.items() if now - v[1] > INTERVIEW_TICKET_TTL]:
                _ticket_turns.pop(k, None)
        rec = _ticket_turns.get(key)
        if rec is None or now - rec[1] > INTERVIEW_TICKET_TTL:
            rec = [0.0, now]
        if rec[0] >= MAX_INTERVIEW_TURNS:
            return False
        rec[0] += 1
        rec[1] = now
        _ticket_turns[key] = rec
        return True


# --------------------------------------------------------------------------
# 题库：批量由大模型生成
# --------------------------------------------------------------------------


@api_bp.post("/bank/generate")
def bank_generate():
    """造题库。默认进后台队列（几十个概念要跑几分钟）；sync=1 时同步跑。

    传 concept_ids 就只给这几个概念造（概念测验页「只给这个概念生成题库」用），
    不传就按中心度取前 12 个最该考的概念。
    """
    uid = g.get("uid", "")
    data = request.get_json(silent=True) or {}
    topic_id = data.get("topic_id") or data.get("topic")
    if not topic_id:
        return jsonify({"ok": False, "error": "缺少 topic_id"}), 400

    # 造题是最费 token 的动作（一个概念一次大模型调用）。默认只给前 12 个
    # 最该考的概念、每概念 3 题 —— 够练了，别一上来就把整个主题烧一遍。
    cids = [str(x) for x in (data.get("concept_ids") or []) if str(x).strip()]
    payload = {
        "action": "bank",
        "topic_id": topic_id,
        "per_concept": max(1, min(6, _as_int(data.get("per_concept"), 3))),
        "concurrency": max(1, min(_as_int(data.get("concurrency"), 4), 8)),
        "limit_concepts": 1 if cids else max(1, min(_as_int(data.get("limit_concepts"), 12), 50)),
        "types": data.get("types") or None,
    }
    if cids:
        payload["concept_ids"] = cids

    payload["user_id"] = uid  # 后台按发起账号选档
    # 一律入队：曾经允许 {"sync": true} 在请求线程里直跑，等于绕过 queue_guard，
    # 并发占满工作线程并加速消耗模型额度。长任务只走后台队列。
    with deps.db() as s:
        denied = limits.queue_guard(s, uid, exempt=quota.is_exempt(s, uid))
        if denied:
            return denied
        item = cas.enqueue(
            s, kind="quiz", payload=payload, topic_id=topic_id, user_id=uid
        )
        work_id = item.id
    deps.runtime().wake(
        "bank.queued",
        f"造题库任务已排队 · 每概念 {payload['per_concept']} 题"
        + (f" · 指定 {len(cids)} 个概念" if cids else ""),
        topic_id=topic_id,
        actor="examiner",
    )
    return jsonify({"ok": True, "queued": True, "work_id": work_id, "concept_ids": cids})


@api_bp.get("/bank/status")
def bank_status():
    """题库覆盖情况：每个概念几道题、缺哪些题型、还有没有任务在跑。"""
    topic_id = request.args.get("topic_id") or request.args.get("topic")
    if not topic_id:
        return jsonify({"ok": False, "error": "缺少 topic_id"}), 400
    with deps.db() as s:
        cov = bank_mod.coverage(topic_id, s)
        # 只数这个主题的任务：队列是全局的，不限定主题会把别人的造题算进「你在造题中」
        pending = cas.pending_counts(s, topic_id=topic_id)
    return jsonify(
        {
            "ok": True,
            **cov,
            "pending_quiz": pending.get("quiz:open", 0) + pending.get("quiz:running", 0),
        }
    )


@api_bp.get("/questions")
def list_questions():
    topic_id = request.args.get("topic_id") or None
    qtype = request.args.get("type") or None
    limit = max(1, min(request.args.get("limit", 50, type=int) or 50, 200))
    with deps.db() as s:
        stmt = (
            select(Question)
            .where(Question.topic_id.in_(_owned_topic_ids(s)))
            .order_by(Question.created_at.desc())
            .limit(limit)
        )
        if topic_id:
            stmt = stmt.where(Question.topic_id == topic_id)
        if qtype:
            stmt = stmt.where(Question.type == qtype)
        rows = s.scalars(stmt).all()
        names = {}
        for q in rows:
            for cid in q.concept_ids or []:
                if cid not in names:
                    from ...db.models import Concept

                    c = s.get(Concept, cid)
                    names[cid] = c.name if c else cid
    return jsonify(
        {
            "ok": True,
            "questions": [
                {
                    **_q(q),
                    "concept_names": [names.get(c, c) for c in (q.concept_ids or [])],
                    "stem_preview": (q.stem or "")[:80],
                }
                for q in rows
            ],
        }
    )


# --------------------------------------------------------------------------
# 练习
# --------------------------------------------------------------------------


@api_bp.get("/practice/next")
def practice_next():
    """取下一道题：① 到期复习 → ② 题库现成题 → ③ 提示先造题。

    取题只读题库、不调模型，所以永远是毫秒级；题库空时返回 need_bank，
    让用户去点「整主题造题库」，而不是让一次「下一题」偷偷变成造题。
    """
    concept_id = request.args.get("concept_id") or None
    topic_id = request.args.get("topic_id") or None
    uid = g.get("uid", "")

    with deps.db() as s:
        due = scheduler.due_items(s, user_id=uid, limit=1, topic_id=topic_id)
        if due:
            item = due[0]
            q = s.get(Question, item.question_id) if item.question_id else None
            if q:
                return jsonify(
                    {
                        "ok": True,
                        "question": _q(q),
                        "reason": "到期复习",
                        "review_item_id": item.id,
                    }
                )

        # ② 题库现成题：概念匹配优先，没做过的最先出；都做过了就出最久没做的。
        # 只查自己的主题，避免拿别人的题库当自己的练习。
        bank_q = None
        tid = topic_id
        if not tid and concept_id:
            c = s.get(Concept, concept_id)
            tid = c.topic_id if c else None
        if tid:
            owner = s.scalar(select(Topic.user_id).where(Topic.id == tid))
            if owner == uid:
                rows = s.scalars(
                    select(Question)
                    .where(Question.topic_id == tid, Question.status == "active")
                    .limit(300)
                ).all()
                candidates = [
                    q
                    for q in rows
                    if not concept_id or concept_id in (q.concept_ids or [])
                ]
                if candidates:
                    seen = dict(
                        s.execute(
                            select(Attempt.question_id, func.max(Attempt.created_at))
                            .where(
                                Attempt.user_id == uid,
                                Attempt.question_id.in_([q.id for q in candidates]),
                            )
                            .group_by(Attempt.question_id)
                        ).all()
                    )
                    fresh = [q for q in candidates if q.id not in seen]
                    bank_q = random.choice(fresh) if fresh else min(
                        candidates, key=lambda q: seen.get(q.id) or datetime.datetime.min
                    )
        if bank_q is not None:
            return jsonify(
                {
                    "ok": True,
                    "question": _q(bank_q),
                    "reason": "题库现成题",
                    "source": "bank",
                }
            )

    # 取题不造题：题库空就直接让用户去造题，不在请求里调模型。
    # 造题统一走后台「整主题造题库」，取题路径保持毫秒级。
    where = "这个概念" if concept_id else "这个主题"
    return jsonify(
        {
            "ok": True,
            "question": None,
            "need_bank": True,
            "reason": f"{where}的题库还是空的：先点「整主题造题库」，造完后取题就是秒开。",
        }
    )


@api_bp.post("/questions/generate")
def generate_question():
    """显式出题：必须指定所属主题，可再指定概念与题型。"""
    data = request.get_json(silent=True) or {}
    # 必须带 topic_id 归属锚点：否则 examiner.generate 在 topic_id 为空时会走
    # _pick_concept(s, None)——该函数无 topic_id 时不过滤主题，直接全局挑中心度最高的
    # 概念，把题写进别人的主题、并全文检索读回其私密资料片段（跨租户 IDOR）。
    # 归属校验交给 _guard_resource_owner：body 里出现 topic_id，它就会按 Topic.user_id
    # 收口，非本人主题一律拦下；concept_id 也会按 concept→topic→user 校验。
    topic_id = data.get("topic_id") or data.get("topic")
    if not topic_id:
        return jsonify({"ok": False, "error": "缺少 topic_id"}), 400
    qtype = data.get("type")
    if qtype is not None:
        from ...agents.quiz import QUESTION_TYPES

        if qtype not in QUESTION_TYPES:
            return jsonify({"ok": False, "error": "未知题型"}), 400
    res = deps.agent("examiner").generate(
        {
            "concept_id": data.get("concept_id"),
            "topic_id": topic_id,
            "type": qtype,
            "context": data.get("context", "practice"),
        }
    )
    return jsonify(res)


def _q(q: Question) -> dict:
    from ...agents.quiz import TYPE_META

    return {
        "id": q.id,
        "type": q.type,
        "type_label": TYPE_META.get(q.type, {}).get("label", q.type),
        "context": q.context,
        "stem": q.stem,
        "options": q.options or [],
        "concept_ids": q.concept_ids or [],
        "difficulty": q.difficulty,
    }


@api_bp.post("/practice/answer")
def practice_answer():
    data = request.get_json(silent=True) or {}
    question_id = data.get("question_id")
    if not isinstance(question_id, str) or not question_id:
        return jsonify({"ok": False, "error": "缺少 question_id"}), 400
    uid = g.get("uid", "")
    with deps.db() as s:
        denied = limits.grade_rate_guard(uid, exempt=quota.is_exempt(s, uid))
    if denied:
        return denied
    res = deps.agent("examiner").run(
        {
            "action": "grade",
            "question_id": question_id,
            # 截断 + 强制 str：判分 answer 会进 prompt 和落库，不截断可被超长文本
            # 击穿 char_budget（单次调用灌超大 prompt）并撑爆 Attempt.answer。
            "answer": str(data.get("answer") or "")[: limits.MAX_INPUT_CHARS],
            "confidence": data.get("confidence", 0.5),
            "hints_used": data.get("hints_used", 0),
            "time_spent": data.get("time_spent", 0),
        }
    )

    # 写回复习队列（SM-2 简化版）
    review_id = data.get("review_item_id")
    if review_id:
        with deps.db() as s:
            item = s.get(ReviewItem, review_id)
            if item is not None:
                scheduler.schedule_next(item, _as_float(res.get("score"), 0.0))
                s.commit()
    return jsonify(res)


@api_bp.get("/attempts")
def list_attempts():
    """作答记录。传 concept_id 只看这个概念的历史（概念测验页的「历史作答」用）。

    Attempt 只记 question_id，概念要经 Question.concept_ids 反查。
    """
    cid = request.args.get("concept_id") or None
    topic_id = request.args.get("topic_id") or None
    limit = max(1, min(request.args.get("limit", 30, type=int) or 30, 200))
    with deps.db() as s:
        # 归属以 Attempt.user_id 为准（examiner 现在会写，历史行有迁移回填）
        stmt = select(Attempt).where(Attempt.user_id == g.get("uid", ""))
        if cid:
            qstmt = select(Question.id, Question.concept_ids, Question.type)
            if topic_id:
                qstmt = qstmt.where(Question.topic_id == topic_id)
            qids = [
                qid
                for qid, cids, _t in s.execute(qstmt).all()
                if cid in (cids or [])
            ]
            if not qids:
                return jsonify({"ok": True, "attempts": []})
            stmt = stmt.where(Attempt.question_id.in_(qids))
        rows = s.scalars(stmt.order_by(Attempt.created_at.desc()).limit(limit)).all()
        qmap = {}
        wanted = [a.question_id for a in rows if a.question_id]
        if wanted:
            for q in s.scalars(select(Question).where(Question.id.in_(wanted))).all():
                qmap[q.id] = q
    return jsonify(
        {
            "ok": True,
            "attempts": [
                {
                    "id": a.id,
                    "question_id": a.question_id,
                    "stem_preview": ((qmap.get(a.question_id).stem) if a.question_id in qmap else "")[:80],
                    "qtype": (qmap[a.question_id].type if a.question_id in qmap else ""),
                    "score": a.score,
                    "level": a.level,
                    "feedback": a.feedback,
                    "graded_by": a.graded_by,
                    "matched": a.matched_criteria or [],
                    "missed": a.missed_criteria or [],
                    "wrong": a.wrong_criteria or [],
                    "created_at": a.created_at.isoformat() if a.created_at else None,
                }
                for a in rows
            ],
        }
    )


# --------------------------------------------------------------------------
# 一套卷：取题 → 连做几题 → 统一判分 → 出小结
#
# 目的不是"多做题"，是回答一个问题：**这个概念/这个主题，用户到底学到没有**。
# 所以每套卷都要给出掌握度前后对比 + 漏了什么 + 下一步该干嘛。
# --------------------------------------------------------------------------

QUIZ_SIZE_DEFAULT = 4
QUIZ_SIZE_MAX = 8
# 取题（所有 scope）都只读题库，不在请求里调模型；题库不够时返回 need_bank。
# 每日随机小测题量可以更大，因为它同样只是从题库抽题。
DAILY_SIZE_MAX = 30
# 没答过就当作"基本不会"（比 0 保守一点，避免完全没接触过的概念垄断整张卷）
DAILY_DEFAULT_MASTERY = 0.25
# 自报档位对每日小测的额外权重：越"不知道"越容易被抽到。
# 掌握度权重是连续的，但自报是用户明说的"这块我不行"，信号更强，所以再乘一层。
DAILY_STATE_WEIGHT = {0: 2.4, 1: 1.8, 2: 1.0, 3: 0.35}


def _mastery_of(s, concept_id: str | None) -> float:
    if not concept_id:
        return 0.0
    lc = s.scalar(
        select(LearnerConcept).where(
            LearnerConcept.concept_id == concept_id,
            LearnerConcept.user_id == g.get("uid", ""),
        )
    )
    return float(lc.mastery) if lc else 0.0


def _topic_mastery(s, topic_id: str | None) -> float:
    """主题平均掌握度（综合测验用）。"""
    if not topic_id:
        return 0.0
    concepts = s.scalars(select(Concept).where(Concept.topic_id == topic_id).limit(200)).all()
    if not concepts:
        return 0.0
    vals = [min(1.0, _mastery_of(s, c.id)) for c in concepts]
    return sum(vals) / len(vals)


def _clip(items, n: int = 40, keep: int = 4) -> list[str]:
    """判分反馈里会夹带「正确答案：…」整句，直接铺到小结上没法看 —— 截断。

    同时丢掉以「正确答案」开头的（那是对答案，不是"你漏了什么"）。
    """
    out: list[str] = []
    for x in items or []:
        t = str(x).strip()
        if not t or t.startswith("正确答案"):
            continue
        out.append(t if len(t) <= n else t[:n] + "…")
        if len(out) >= keep:
            break
    return out


def _readable_criteria(s, items) -> list[str]:
    """判分记的是 rubric criterion 的 id（rbc_xxx），直接铺到小结上是天书 —— 换成评分标准原文。"""
    raw = [str(x).strip() for x in items or [] if str(x).strip()]
    ids = [x for x in raw if x.startswith("rbc_")]
    if not ids:
        return raw
    rows = s.scalars(select(RubricCriterion).where(RubricCriterion.id.in_(ids))).all()
    # 标准文本里带 "required：" 之类的标记前缀，展示时去掉，只留给学习者看的点
    texts = {
        r.id: re.sub(r"^\s*(required|optional)\s*[:：]\s*", "", (r.text or "").strip(), flags=re.I)
        for r in rows
    }
    return [texts.get(x) or x for x in raw]


def _bank_questions(s, topic_id: str | None, concept_id: str | None, limit: int, exclude: set):
    """从题库取题（不花 token）：概念匹配的优先。"""
    if not topic_id:
        return []
    rows = s.scalars(
        select(Question)
        .where(Question.topic_id == topic_id, Question.status == "active")
        .limit(300)
    ).all()
    hit = [
        q
        for q in rows
        if (not concept_id or concept_id in (q.concept_ids or [])) and q.id not in exclude
    ]
    return hit[:limit]


def pick_daily_questions(
    s,
    topic_id: str | None,
    size: int,
    user_id: str = "",
    today: str | None = None,
    alpha: float = 2.0,
) -> list[Question]:
    """今天这套卷：从题库里按「掌握度越低越容易抽到」加权、无放回抽 size 题。

    当天固定：种子 = (user, topic, 日期)，同一天刷新/重进都是同一批题，才算"每天一套"；
    权重只影响被抽中的概率，不改变"这是套随机综合卷"的体感。
    算法用 Efraimidis-Spirakis：key = u**(1/w)，取 top-k，一趟遍历即可。
    全程不调模型 —— 题库题不花 token，也就不会出现此前"点了要等十几秒"的情况。
    """
    # 默认参数在导入时求值，那时还没有请求上下文（直接写 g.xxx 会抛 RuntimeError），
    # 所以默认值留空串，进了函数体再回落到当前登录账号
    user_id = user_id or g.get("uid", "")
    if not topic_id or size <= 0:
        return []
    today = today or datetime.date.today().isoformat()
    rows = s.scalars(
        select(Question)
        .where(Question.topic_id == topic_id, Question.status == "active")
        .limit(600)
    ).all()
    if not rows:
        return []

    lcs = s.scalars(
        select(LearnerConcept).where(LearnerConcept.user_id == user_id).limit(1000)
    ).all()
    mastery = {lc.concept_id: float(lc.mastery or 0.0) for lc in lcs}
    states = {lc.concept_id: lc.self_state for lc in lcs if lc.self_state is not None}
    seed = hashlib.sha1(f"{user_id}|{topic_id}|{today}".encode()).digest()
    rng = random.Random(int.from_bytes(seed[:8], "big"))

    scored: list[tuple[float, Question]] = []
    for q in rows:
        cids = [c for c in (q.concept_ids or []) if c]
        m = (
            sum(min(1.0, mastery.get(c, DAILY_DEFAULT_MASTERY)) for c in cids) / len(cids)
            if cids
            else DAILY_DEFAULT_MASTERY
        )
        w = 1.0 + alpha * (1.0 - min(1.0, max(0.0, m)))
        # 自报权重取这张题涉及的概念里**最低**的那档：
        # 一道题只要沾上"没听过"的概念，就该被优先考到。
        st = [states[c] for c in cids if c in states]
        if st:
            w *= DAILY_STATE_WEIGHT.get(min(st), 1.0)
        u = rng.random()
        if u <= 0.0:  # 极小概率抽到 0，避开 pow 的下边界
            u = 1e-9
        scored.append((u ** (1.0 / w), q))
    scored.sort(key=lambda x: x[0], reverse=True)
    return [q for _k, q in scored[:size]]


@api_bp.post("/quiz/start")
def quiz_start():
    """开一套卷：只从题库取题，不在请求里调模型。

    题库不够时返回 need_bank，让用户先走后台「整主题造题库」；
    这样取题永远是毫秒级。scope=single / due / mixed / daily。
    """
    data = request.get_json(silent=True) or {}
    topic_id = data.get("topic_id") or None
    concept_id = data.get("concept_id") or None
    scope = data.get("scope") or ("single" if concept_id else "mixed")
    # 每日随机小测纯抽题库，题量上限放宽；其它 scope 仍按题库可用量控制
    cap = DAILY_SIZE_MAX if scope == "daily" else QUIZ_SIZE_MAX
    try:
        size = max(
            1, min(cap, _as_int(data.get("size"), QUIZ_SIZE_DEFAULT))
        )
    except (TypeError, ValueError):
        size = QUIZ_SIZE_DEFAULT
    if scope == "single" and not concept_id:
        return jsonify({"ok": False, "error": "单概念测验需要 concept_id"}), 400

    picked: list[Question] = []
    review_map: dict[str, str] = {}
    picked_ids: list[str] = []
    mastery_before = 0.0
    with deps.db() as s:
        if scope == "daily":
            picked = pick_daily_questions(s, topic_id, min(size, cap))
        elif scope == "due":
            for item in scheduler.due_items(
                s, user_id=g.get("uid", ""), limit=size, topic_id=topic_id
            ):
                q = s.get(Question, item.question_id) if item.question_id else None
                if q:
                    picked.append(q)
                    review_map[q.id] = item.id
        elif scope == "mixed":
            # 跨概念：掌握度低的先考，每个概念先取 1 题
            concepts = list(
                s.scalars(select(Concept).where(Concept.topic_id == topic_id).limit(60)).all()
            )
            concepts.sort(key=lambda c: _mastery_of(s, c.id))
            for c in concepts:
                if len(picked) >= size:
                    break
                picked += _bank_questions(
                    s, topic_id, c.id, 1, {q.id for q in picked}
                )
        else:
            picked = _bank_questions(s, topic_id, concept_id, size, set())

        picked_ids = [q.id for q in picked]
        mastery_before = (
            _mastery_of(s, concept_id) if concept_id else _topic_mastery(s, topic_id)
        )

    # 取题只读题库，不调模型：取题必须快，且不能让「点一下下一题」变成
    # 造题动作（那是后台「整主题造题库」的职责）。
    with deps.db() as s:
        ordered_ids = picked_ids
        by_id = {
            q.id: q
            for q in s.scalars(select(Question).where(Question.id.in_(ordered_ids))).all()
        }
        picked = [by_id[i] for i in ordered_ids if i in by_id]
        names: dict[str, str] = {}
        for q in picked:
            for cid in q.concept_ids or []:
                c = s.get(Concept, cid)
                names[cid] = c.name if c else cid
        out = [
            {
                **_q(q),
                "concept_names": [names.get(x, x) for x in (q.concept_ids or [])],
                "review_item_id": review_map.get(q.id),
            }
            for q in picked
        ]

    if not out:
        # 取题不造题：题库空就直接告诉用户去造题，不用模型现场生成，
        # 这样「取题」永远是毫秒级的。
        where = "这个概念" if concept_id else "这个主题"
        return jsonify(
            {
                "ok": True,
                "questions": [],
                "need_bank": True,
                "reason": f"{where}的题库还是空的：先点「整主题造题库」，"
                "造完后回来取题就是秒开。",
            }
        )

    return jsonify(
        {
            "ok": True,
            "quiz_id": new_id("qz"),
            "scope": scope,
            "concept_id": concept_id,
            "size": len(out),
            "questions": out,
            "mastery_before": round(mastery_before, 3),
            "need_bank": len(out) < size,
            "source": "bank",
        }
    )


@api_bp.post("/quiz/submit")
def quiz_submit():
    """交卷：逐题判分 → 写回掌握度与复习队列 → 出小结（前后对比 + 建议）。"""
    data = request.get_json(silent=True) or {}
    topic_id = data.get("topic_id") or None
    concept_id = data.get("concept_id") or None
    scope = data.get("scope") or ("single" if concept_id else "mixed")
    # 条数上限：一套卷最多 30 题，这里留 200 的余量；不限条数会被塞进海量作答，
    # 每条都触发一次判分调用 + 一次落库（M-4 存储耗尽）。
    answers = [a for a in (data.get("answers") or []) if isinstance(a, dict)][:200]
    if not answers:
        return jsonify({"ok": False, "error": "没有提交任何作答"}), 400
    uid = g.get("uid", "")
    with deps.db() as s:
        denied = limits.grade_rate_guard(uid, exempt=quota.is_exempt(s, uid))
    if denied:
        return denied
    examiner = deps.agent("examiner")
    with deps.db() as s:
        before = _mastery_of(s, concept_id) if concept_id else _topic_mastery(s, topic_id)

    per: list[dict] = []
    scores: list[float] = []
    missed_all: list[str] = []
    wrong_all: list[str] = []
    for a in answers:
        qid = a.get("question_id")
        if not isinstance(qid, str) or not qid:
            continue
        res = examiner.run(
            {
                "action": "grade",
                "question_id": qid,
                # 截断 + 强制 str：防超长 answer 击穿 char_budget 并撑爆 Attempt.answer
                "answer": str(a.get("answer") or "")[: limits.MAX_INPUT_CHARS],
                "confidence": a.get("confidence", 0.5),
            }
        )
        # 判分没跑起来（题目被删 / 内部错误）：别当成 0 分。以前会按 score=0
        # 收下，用户明明答了却被判全错。
        if isinstance(res, dict) and res.get("ok") is False:
            continue
        score = max(0.0, min(1.0, _as_float(res.get("score"), 0.0)))
        scores.append(score)
        missed_all += [str(x) for x in (res.get("missed") or [])]
        wrong_all += [str(x) for x in (res.get("wrong") or [])]
        per.append(
            {
                "question_id": qid,
                "score": round(score, 3),
                "level": res.get("level", 0),
                "feedback": res.get("feedback", ""),
                "matched": _clip(res.get("matched")),
                "missed": _clip(res.get("missed")),
                "wrong": _clip(res.get("wrong")),
                "graded_by": res.get("graded_by", "examiner"),
            }
        )
        rid = a.get("review_item_id")
        if rid:
            with deps.db() as s:
                item = s.get(ReviewItem, rid)
                if item is not None:
                    scheduler.schedule_next(item, score)
                    s.commit()

    if not scores:
        return jsonify({"ok": False, "error": "没有有效作答"}), 400

    avg = sum(scores) / len(scores)
    with deps.db() as s:
        after = _mastery_of(s, concept_id) if concept_id else _topic_mastery(s, topic_id)
        next_review = None
        if concept_id:
            lc = s.scalar(
                select(LearnerConcept).where(
                    LearnerConcept.concept_id == concept_id,
                    LearnerConcept.user_id == g.get("uid", ""),
                )
            )
            next_review = lc.next_review.isoformat() if lc and lc.next_review else None
            days = lc.interval_days if lc else None
        else:
            days = None
        # 读 rubric 原文也要在这个会话里完成：deps.db() 退出时就 close 了，
        # 再把 s 用在块外等于重新开一个没人关的连接。
        gaps = _clip(
            _readable_criteria(s, list(dict.fromkeys(missed_all + wrong_all))),
            n=24,
            keep=4,
        )
    if avg >= 0.8:
        advice = "学到了：这个可以先放下，按遗忘曲线到期再复验。去练下一个还没掌握的。"
        next_action = "next"
    elif avg >= 0.5:
        advice = "半懂：再练一套把漏的补上" + (f"（主要漏在：{'、'.join(gaps)}）" if gaps else "。")
        next_action = "again"
    else:
        advice = "还没学到：先回学习舱让它重讲一遍" + (f"，重点问：{'、'.join(gaps)}" if gaps else "。")
        next_action = "study"

    artifact_id = None
    if scope == "mixed" and topic_id:
        from ...db.models import Topic

        with deps.db() as s:
            t = s.get(Topic, topic_id)
            body = (
                f"- 题数：{len(scores)}\n"
                f"- 平均得分：{avg:.2f}\n"
                f"- 主题掌握度：{before:.2f} → {after:.2f}\n"
                f"- 集中出错：{'、'.join(gaps) if gaps else '—'}\n"
            )
            art = Artifact(
                id=new_id("art"),
                topic_id=topic_id,
                type="quiz",
                title=f"综合测验小结 · {t.name if t else '主题'}",
                sections=[
                    {"title": "测验统计", "body": body},
                    {"title": "建议", "body": advice},
                ],
                source_snapshot={"scope": scope, "avg": round(avg, 3), "size": len(scores)},
            )
            s.add(art)
            s.commit()
            artifact_id = art.id

    return jsonify(
        {
            "ok": True,
            "scope": scope,
            "concept_id": concept_id,
            "score_avg": round(avg, 3),
            "per_question": per,
            "mastery_before": round(before, 3),
            "mastery_after": round(after, 3),
            "next_review": next_review,
            "next_review_in_days": round(float(days), 1) if days else None,
            "advice": advice,
            "next_action": next_action,
            "gaps": gaps,
            "artifact_id": artifact_id,
        }
    )


# --------------------------------------------------------------------------
# 模拟面试
# --------------------------------------------------------------------------


@api_bp.post("/interview/start")
def interview_start():
    data = request.get_json(silent=True) or {}
    uid = g.get("uid", "")
    topic_id = data.get("topic_id") or None
    # 模拟面试和学习舱一样，必须绑定一个自己的主题：没有主题就拒绝，
    # 否则追问会变成「没有资料依据的泛泛问答」，与「检验这个主题学没学会」脱节。
    if not topic_id:
        return jsonify({
            "ok": False,
            "error": "模拟面试需要一个学习主题：先在左上角选一个，或去「学新主题」新建",
            "need_topic": True,
        }), 400
    with deps.db() as s:
        t = s.get(Topic, topic_id)
        if t is None or (t.user_id or "") != uid:
            return jsonify({"ok": False, "error": "无权访问该主题"}), 403
    deps.bus().publish(
        "interview.started",
        f"场景：{data.get('scene', '通用理解面')}",
        actor="interviewer",
        topic_id=topic_id,
    )
    # 服务端建一场会话：历史、状态都跟着它走，切页/刷新/换设备回来都能接上
    sid = new_id("ivs")
    with deps.db() as s:
        s.add(
            InterviewSession(
                id=sid,
                user_id=uid,
                topic_id=topic_id,
                scene=str(data.get("scene") or "")[:120],
                difficulty=str(data.get("difficulty") or "")[:40],
                pressure=str(data.get("pressure") or "")[:40],
                history=[],
                status="active",
            )
        )
        s.commit()
    ticket = _interview_serializer().dumps(
        {"uid": uid, "topic": data.get("topic_id") or "", "sid": sid}
    )
    return jsonify(
        {
            "ok": True,
            "state": {"history": [], "turn": 0},
            "ticket": ticket,
            "session_id": sid,
        }
    )


@api_bp.get("/interview/session/<sid>")
def interview_session_get(sid: str):
    """读取一场面试的当前状态：页面切回来照着它渲染，不依赖 localStorage。"""
    uid = g.get("uid", "")
    with deps.db() as s:
        row = _owned_interview(s, sid, uid)
        if row is None:
            return jsonify({"ok": False, "error": "面试不存在"}), 404
        out = {
            "id": row.id,
            "topic_id": row.topic_id,
            "scene": row.scene,
            "difficulty": row.difficulty,
            "pressure": row.pressure,
            "history": row.history or [],
            "status": row.status or "active",
        }
    return jsonify({"ok": True, "session": out})


@api_bp.post("/interview/turn/stream")
def interview_turn_stream():
    """流式提问：模型一边生成一边推，首字几秒就到。

    「面试官很慢」的根因不是模型只慢一点点，而是非流式接口要等整段生成完
    才一次性返回：用户盯着「思考中…」等几十秒，期间还可能被前端 499 掉。
    这里改成 SSE，边想边出字。
    """
    import json as _json

    data = request.get_json(silent=True) or {}
    uid = g.get("uid", "")
    sid = str(data.get("session_id") or "")
    # 有服务端会话就按会话校验：会话只由 /start 创建（开场已付费），
    # 认证强度和 ticket 一样，但不会 30 分钟后过期 —— 面试中途切页、
    # 隔一会儿回来还能接着答。旧客户端仍可只凭 ticket。
    server_history: list[dict] = []
    with deps.db() as s:
        session = _owned_interview(s, sid, uid) if sid else None
        if session is not None:
            server_history = _interview_history(session.history or [])
    if session is None and not _valid_interview_ticket(data.get("ticket"), uid):
        return jsonify({"ok": False, "error": "请先开始一场面试"}), 403
    client_history = _interview_history(data.get("history"))
    if session is not None:
        # 轮数以服务端历史为准：客户端可以少传甚至不传 history，
        # 只按它算轮数的话「20 轮上限」形同虚设（空 history 就永远是第 1 轮）。
        history = (
            client_history if len(client_history) > len(server_history) else server_history
        )
        asked = sum(1 for h in history if h["role"] == "assistant")
        if asked >= MAX_INTERVIEW_TURNS:
            return jsonify({
                "ok": False,
                "error": f"本场面试已达 {MAX_INTERVIEW_TURNS} 轮上限，请查看复盘后重新开始一场",
                "limit_reached": True,
            }), 429
        # 用户这一轮先落库：就算模型生成到一半客户端走了，回来也知道"问了什么"
        _save_interview(current_app._get_current_object(), sid, history)
    else:
        # 旧客户端只凭 ticket：没有服务端会话，只能用客户端历史 + 内存轮次计数
        history = client_history
        if not _claim_interview_turn(data.get("ticket")):
            return jsonify({
                "ok": False,
                "error": f"本场面试已达 {MAX_INTERVIEW_TURNS} 轮上限，请查看复盘后重新开始一场",
                "limit_reached": True,
            }), 429

    agent = deps.agent("interviewer")
    try:
        llm = agent.require_llm()
        prompt = agent.build_prompt({**data, "history": history})
    except Exception as exc:  # noqa: BLE001 - 未配置模型等前置错误直接报给前端
        return jsonify({"ok": False, "error": str(exc)}), 500
    app = current_app._get_current_object()

    with deps.db() as s:
        exempt = quota.is_exempt(s, uid)
    slot = limits.acquire_llm_stream(uid, exempt=exempt)
    if slot is None:
        return limits.stream_busy_payload()

    def gen():
        parts: list[str] = []
        err: str | None = None
        err_exc: Exception | None = None
        # 不能把模型原始输出直接透给用户：推理型端点偶尔会把分析过程写进正文，
        # 再补一个 {"action":...}；前端只能看到「第一字符是不是 {」，过滤不干净。
        # 因此这里先缓冲整轮、走 agent.parse() 归一，只把干净的一句问题推给前端。
        it = llm.stream(prompt, max_tokens=400)
        try:
            try:
                yield "event: meta\ndata: {}\n\n"
                for piece in it:
                    parts.append(piece)
            except GeneratorExit:
                # 客户端断开（切页/刷新）：这里不能 yield，但可以继续把这一轮读完
                # 并落库 —— 用户回来时能看到面试官已经问出的问题，不用重问。
                try:
                    for piece in it:
                        parts.append(piece)
                except Exception:  # noqa: BLE001 - 断开时的二次失败不影响已生成内容
                    pass
                if parts:
                    res = agent.parse("".join(parts), len(history))
                    hist = history + ([{"role": "assistant", "content": res["question"]}]
                                      if res.get("action") == "ask" else [])
                    _save_interview(
                        app, sid, hist, "ended" if res.get("action") == "end" else None
                    )
                raise
            except Exception as exc:  # noqa: BLE001
                err = str(exc)
                err_exc = exc
            if err:
                # 把错误类型透给前端：429 要弹「稍后再试/可自部署」，
                # 其它失败只做普通提示，别都当成限流刷屏。
                from ...llm.client import BudgetExceeded, RateLimitError

                payload = {"ok": False, "error": err}
                if isinstance(err_exc, RateLimitError):
                    payload["rate_limited"] = True
                elif isinstance(err_exc, BudgetExceeded):
                    payload["budget_exceeded"] = True
            elif session is not None:
                payload = agent.parse("".join(parts), len(history))
                # 正常完成也落库：切页回来直接渲染服务端历史
                hist = history + ([{"role": "assistant", "content": payload["question"]}]
                                  if payload.get("action") == "ask" else [])
                _save_interview(
                    app, sid, hist, "ended" if payload.get("action") == "end" else None
                )
            else:
                payload = agent.parse("".join(parts), len(history))
            yield f"event: done\ndata: {_json.dumps(payload, ensure_ascii=False)}\n\n"
        finally:
            slot.release()

    return Response(
        limits.guarded(gen(), slot),
        mimetype="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@api_bp.post("/interview/turn")
def interview_turn():
    """提问 / 追问。signal 只用于决定下一题，不进最终成绩。"""
    data = request.get_json(silent=True) or {}
    # 开场已扣掉唯一的 interview 额度；追问是同一场的延续，不能再按
    # 「额度已耗尽」拦截，否则普通账号开完场就一题都问不了（F12-2）。
    # 用开场签发的短期凭据区分「有效追问」与「绕过开场直接白嫖」。
    uid = g.get("uid", "")
    if not _valid_interview_ticket(data.get("ticket"), uid):
        return jsonify({"ok": False, "error": "请先开始一场面试"}), 403
    if not _claim_interview_turn(data.get("ticket")):
        return jsonify({
            "ok": False,
            "error": f"本场面试已达 {MAX_INTERVIEW_TURNS} 轮上限，请查看复盘后重新开始一场",
            "limit_reached": True,
        }), 429
    history = _interview_history(data.get("history"))
    res = deps.agent("interviewer").run({**data, "history": history})
    sid = str(data.get("session_id") or "")
    if sid and res.get("action") == "ask":
        with deps.db() as s:
            owned = _owned_interview(s, sid, uid)
        if owned is not None:
            _save_interview(
                current_app._get_current_object(),
                sid,
                history + [{"role": "assistant", "content": res.get("question") or ""}],
            )
    return jsonify(res)


@api_bp.post("/interview/report")
def interview_report():
    """面试复盘：确定性统计永远先算出来（turn 数 / 不知道次数 / 断点），
    LLM 可用时再写完整复盘；没接 LLM 也给出统计摘要，绝不让用户白面一场。
    结果落 Artifact —— 「报告」页能看到并导出。"""
    from ...db.base import new_id as _new_id
    from ...db.models import Topic
    from ...llm import prompts as _prompts

    data = request.get_json(silent=True) or {}
    history = data.get("history") or []
    # 会话是服务端事实来源：前端切页回来可能传了不完整的历史，缺了就用库里的
    session_id = str(data.get("session_id") or "")
    if session_id:
        with deps.db() as s:
            ivs = _owned_interview(s, session_id, g.get("uid", ""))
            if ivs is not None and not history:
                history = list(ivs.history or [])
    # 历史逐条/逐字段封顶：否则客户端塞超长 history 会把 transcript 灌爆 char_budget
    history = _interview_history(history)
    topic_id = data.get("topic_id") or None
    if not topic_id and data.get("ticket"):
        # 前端切了主题 / 没选主题时 topic_id 会空；从开场票里捞回那场面试的主题，
        # 否则会建出一份「无主题」Artifact，报告详情按主题归属查 → 永远 404。
        try:
            tdata = _interview_serializer().loads(
                str(data.get("ticket")), max_age=INTERVIEW_TICKET_TTL
            )
            topic_id = (tdata or {}).get("topic") or None
        except (BadSignature, SignatureExpired, TypeError, ValueError):
            topic_id = None
    if topic_id:
        with deps.db() as s:
            t = s.get(Topic, topic_id)
            if t is None or t.user_id != g.get("uid", ""):
                topic_id = None
    if not topic_id:
        return jsonify(
            {"ok": False, "error": "这场面试没有绑定学习主题，请先在左上角选择主题再生成复盘"}
        ), 400
    scene = data.get("scene", "通用理解面")
    difficulty = data.get("difficulty", "中等")
    pressure = data.get("pressure") or ("高" if scene == "快问快答压力面" else "中")
    if not history:
        return jsonify({"ok": False, "error": "没有面试记录，先打完一场"}), 400
    uid = g.get("uid", "")

    turns = [h for h in history if h.get("role") == "user"]
    questions = [h for h in history if h.get("role") == "assistant"]
    unknowns = sum(1 for t in turns if "不知道" in (t.get("content") or ""))
    avg_len = (
        sum(len(t.get("content") or "") for t in turns) // max(1, len(turns))
    )
    stats = (
        f"- 场景：{scene}\n"
        f"- 面试官提问 {len(questions)} 个 · 你回答 {len(turns)} 轮\n"
        f"- 说「不知道」{unknowns} 次（不扣分，但该线会被标记为已断）\n"
        f"- 平均每轮回答约 {avg_len} 字"
    )
    sections = [{"title": "面试统计", "body": stats}]

    transcript = "\n".join(
        ("面试官" if h.get("role") == "assistant" else "你") + "：" + (h.get("content") or "")
        for h in history
    )

    narrative = ""
    llm_note = ""
    try:
        llm = deps.agent("reporter").require_llm()
        scene_profile = _prompts.interview_profile(scene, difficulty, pressure)[
            "scene_profile"
        ]
        narrative = llm.complete(
            _prompts.build(
                "P10_review",
                transcript=transcript,
                scene=scene,
                difficulty=difficulty,
                scene_profile=scene_profile,
            )
        ).strip()
    except Exception as exc:
        llm_note = f"（完整复盘需要 LLM，当前不可用：{exc}。下面是统计摘要，配置好模型后可重新生成。）"
    if narrative:
        sections.append({"title": "复盘报告", "body": narrative})
    elif llm_note:
        sections.append({"title": "复盘报告", "body": llm_note})

    with deps.db() as s:
        topic = s.get(Topic, topic_id) if topic_id else None
        art = Artifact(
            id=_new_id("art"),
            topic_id=topic_id,
            type="interview",
            title=f"模拟面试复盘 · {scene}" + (f" · {topic.name}" if topic else ""),
            sections=sections,
            source_snapshot={
                "scene": scene,
                "turns": len(turns),
                "questions": len(questions),
                "unknowns": unknowns,
            },
        )
        s.add(art)
        s.commit()
        aid = art.id

    deps.bus().publish(
        "interview.reported",
        f"面试复盘已生成（{len(turns)} 轮回答）",
        actor="reporter",
        topic_id=topic_id,
    )
    # 复盘已出：会话收尾，切页回来看到的是复盘而不是"继续作答"
    if session_id:
        with deps.db() as s:
            ivs = _owned_interview(s, session_id, uid)
            if ivs is not None:
                ivs.status = "ended"
                if not ivs.history:
                    ivs.history = history
                s.commit()
    return jsonify({"ok": True, "artifact_id": aid, "sections": sections})


# --------------------------------------------------------------------------
# 报告
# --------------------------------------------------------------------------


@api_bp.post("/reports/generate")
def generate_report():
    data = request.get_json(silent=True) or {}
    res = deps.agent("reporter").run(
        {"topic_id": data.get("topic_id"), "type": data.get("type", "report")}
    )
    return jsonify(res)


@api_bp.get("/reports")
def list_reports():
    with deps.db() as s:
        rows = s.scalars(
            select(Artifact)
            .where(Artifact.topic_id.in_(_owned_topic_ids(s)))
            .order_by(Artifact.created_at.desc())
            .limit(30)
        ).all()
    return jsonify(
        {
            "ok": True,
            "reports": [
                {
                    "id": a.id,
                    "title": a.title,
                    "type": a.type,
                    "version": a.version,
                    "topic_id": a.topic_id,
                    "created_at": a.created_at.isoformat() if a.created_at else None,
                }
                for a in rows
            ],
        }
    )


@api_bp.get("/reports/<artifact_id>")
def get_report(artifact_id: str):
    with deps.db() as s:
        a = s.get(Artifact, artifact_id)
        t = s.get(Topic, a.topic_id) if a and a.topic_id else None
        if t is None or t.user_id != g.get("uid", ""):
            return jsonify({"ok": False, "error": "报告不存在"}), 404
        return jsonify(
            {
                "ok": True,
                "report": {
                    "id": a.id,
                    "title": a.title,
                    "type": a.type,
                    "sections": a.sections or [],
                },
            }
        )


@api_bp.get("/reports/<artifact_id>/markdown")
def report_markdown(artifact_id: str):
    from ...agents.reporter import ReporterAgent

    with deps.db() as s:
        a = s.get(Artifact, artifact_id)
        t = s.get(Topic, a.topic_id) if a and a.topic_id else None
        if t is None or t.user_id != g.get("uid", ""):
            return jsonify({"ok": False, "error": "报告不存在"}), 404
        md = ReporterAgent.to_markdown(a)
    return Response(
        md,
        mimetype="text/markdown; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{a.id}.md"'},
    )
