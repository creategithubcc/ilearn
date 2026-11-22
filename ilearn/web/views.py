"""页面路由（文档 7.1）：首页叫"今日"，不叫"仪表盘"。

用户打开只想问一个问题：现在该干嘛？
"""

from __future__ import annotations

from flask import Blueprint, g, redirect, render_template, request
from sqlalchemy import select

from ..db.models import Artifact, Concept, Topic
from . import deps

views_bp = Blueprint("views", __name__)

CURRENT_TOPIC_COOKIE = "ilearn.topic"


def _topics():
    """当前主题存在 cookie 里，服务端渲染时就选中 —— 换页面不丢，用户才能始终
    看到同一个知识体系，而不是每次都回到"（未选择）"或跳到最新建的那个。"""
    cur = request.cookies.get(CURRENT_TOPIC_COOKIE, "") or ""
    uid = g.get("uid", "")  # 数据隔离：只列自己名下的主题
    if not uid:
        return []  # 未登录时连 user_id="" 的历史孤儿主题也不该出现在下拉里
    with deps.db() as s:
        rows = s.scalars(
            select(Topic)
            .where(Topic.user_id == uid)
            .order_by(Topic.created_at.desc())
            .limit(50)
        ).all()
    return [
        {"id": t.id, "name": t.name, "goal_type": t.goal_type, "sel": t.id == cur}
        for t in rows
    ]


@views_bp.get("/")
def today():
    return render_template("today.html", page="today", topics=_topics())


@views_bp.get("/start")
def start_page():
    """首次引导：一句话 → 建图 → 摸底 → 体检 → 计划。"""
    return render_template("start.html", page="start", topics=_topics())


@views_bp.get("/study")
def study():
    return render_template("study.html", page="study", topics=_topics())


@views_bp.get("/chat")
def chat_page():
    """多会话对话：左侧会话列表，右侧消息流。"""
    return render_template("chat.html", page="chat", topics=_topics())


@views_bp.get("/llm")
def llm_page():
    """LLM 配置已合并进设置页，旧地址重定向。"""
    return redirect("/settings")


@views_bp.get("/map")
def map_page():
    """地图已并入「练习」页（概念掌握度面板），旧地址重定向。"""
    return redirect("/practice")


@views_bp.get("/practice")
def practice():
    return render_template("practice.html", page="practice", topics=_topics())


@views_bp.get("/practice/<concept_id>")
def concept_quiz(concept_id: str):
    """概念测验页：一个概念一套卷（独立 URL，可刷新/后退/分享）。"""
    uid = g.get("uid", "")
    if not uid:
        # 概念卷挂在某个账号的主题下，匿名访问回练习页（静默，不弹登录）
        return redirect("/practice")
    owned = select(Topic.id).where(Topic.user_id == uid)
    with deps.db() as s:
        c = s.get(Concept, concept_id)
        if c is None:
            # 兼容「用名字当 URL」的友好链接：同名概念也必须限定在自己的主题里
            c = s.scalar(
                select(Concept)
                .where(Concept.name == concept_id, Concept.topic_id.in_(owned))
                .limit(1)
            )
        if c is None or not c.topic_id:
            return redirect("/practice")
        # URL 里可能是名字，但下游所有接口都按真实 id 工作，这里统一还原
        concept_id = c.id
        topic = s.get(Topic, c.topic_id)
        if topic is None or topic.user_id != uid:
            return redirect("/practice")
        name = c.name
        one_line = c.one_line or ""
        why = c.why_it_matters or ""
        verify = c.verification_question or ""
        tid = c.topic_id
        tname = topic.name if topic else ""
    return render_template(
        "quiz.html",
        page="quiz",
        topics=_topics(),
        concept={"id": concept_id, "name": name, "one_line": one_line, "why": why, "verify": verify},
        topic={"id": tid, "name": tname},
    )


@views_bp.get("/interview")
def interview():
    return render_template("interview.html", page="interview", topics=_topics())


@views_bp.get("/terms")
def terms_page():
    return render_template("terms.html", page="terms", topics=_topics())


@views_bp.get("/report")
def report_list():
    uid = g.get("uid", "")
    rows = []
    if uid:
        # 不登录也能进这个页面：只是没有"我的报告"可列。
        # 原来未登录直接 redirect("/")，点「报告」会落到「总览」，像导航坏了。
        with deps.db() as s:
            owned = select(Topic.id).where(Topic.user_id == uid)
            rows = s.scalars(
                select(Artifact)
                .where(Artifact.topic_id.in_(owned))
                .order_by(Artifact.created_at.desc())
                .limit(30)
            ).all()
    return render_template(
        "report.html",
        page="report",
        topics=_topics(),
        reports=[
            {"id": a.id, "title": a.title, "type": a.type, "topic_id": a.topic_id} for a in rows
        ],
    )


@views_bp.get("/report/<artifact_id>")
def report_detail(artifact_id: str):
    uid = g.get("uid", "")
    if not uid:
        return redirect("/report")
    with deps.db() as s:
        a = s.get(Artifact, artifact_id)
        t = s.get(Topic, a.topic_id) if a and a.topic_id else None
        if t is None or t.user_id != uid:
            return redirect("/report")
        sections = a.sections or []
        title = a.title
    return render_template(
        "report_detail.html", page="report", sections=sections, title=title
    )


@views_bp.get("/library")
def library():
    return render_template("library.html", page="library", topics=_topics())


@views_bp.get("/settings")
def settings():
    return render_template("settings.html", page="settings", topics=_topics())
