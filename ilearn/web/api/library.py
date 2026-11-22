"""资料库与主题：上传、解析入队、覆盖率、段落查看。

上传只做两件事：落盘 + 入队一条 parse 任务；真正的解析交给后台 worker，
这样大文件不会把 HTTP 请求堵死。
"""

from __future__ import annotations

import pathlib
import re
from typing import Any

from flask import g, jsonify, request
from sqlalchemy import func, select

from ...db.base import new_id
from ...db.models import Claim, LearnerProfile, Passage, Source, Topic, WorkItem
from ...engine import cas
from ...ingest import dedupe, parser
from ...llm import prompts
from ...retrieval import hybrid
from .. import deps, limits, quota
from . import api_bp

# 只收纯文本：其它格式（pdf/docx/html）要么依赖额外解析库，要么容易被塞进二进制垃圾
ALLOWED_EXT = {".txt", ".md", ".markdown"}
# 单文件上限：几千字的资料远够用，留余量防误传大文件
MAX_UPLOAD_BYTES = 20 * 1024 * 1024


def _as_int(value, default: int) -> int:
    """宽松转 int：前端传 "3" / null / 乱码都不能让接口 500。"""
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return default


def _owned_topic_ids(s):
    """当前账号名下所有主题 id：列表类接口一律用它做子查询，不能省略过滤条件。"""
    return select(Topic.id).where(Topic.user_id == g.get("uid", ""))


def _owned_source(s, source_id: str):
    """资料归属：Source → Topic.user_id；不是自己的一律当不存在（404 而非 403）。"""
    src = s.get(Source, source_id)
    if src is None or not src.topic_id:
        return None
    t = s.get(Topic, src.topic_id)
    if t is None or t.user_id != g.get("uid", ""):
        return None
    return src


def _safe_name(name: str) -> str:
    return re.sub(r"[^\w.\-\u4e00-\u9fff]", "_", name or "unnamed")[:120]


def _stem_name(name: str) -> str:
    """文件名 → 主题名：去掉扩展名、限长、空则兜底。"""
    stem = pathlib.Path(name or "").stem.strip()
    return (stem[:60] or "未命名主题")


def _ensure_topic(s, desired: str, user_id: str) -> Topic:
    """按文件名新建一个同名主题；重名则加序号，保证每次上传都是自己的主题。

    重名判断限定在同一账号内 —— 别人有同名主题不该影响我的命名。
    """
    name = desired
    i = 2
    while (
        s.scalar(select(Topic).where(Topic.name == name, Topic.user_id == user_id))
        is not None
    ):
        name = f"{desired} ({i})"
        i += 1
    t = Topic(id=new_id("tpc"), user_id=user_id, name=name, one_line="", goal_type="map")
    s.add(t)
    s.flush()
    # 画像一起建：planner 排今日计划要读这里的每天时间预算
    prof = LearnerProfile(user_id=user_id, topic_id=t.id, goal_type="map", time_budget=30)
    s.add(prof)
    s.commit()
    return t


# --------------------------------------------------------------------------
# 主题
# --------------------------------------------------------------------------


@api_bp.get("/topics")
def list_topics():
    with deps.db() as s:
        rows = s.scalars(
            select(Topic)
            .where(Topic.user_id == g.get("uid", ""))
            .order_by(Topic.created_at.desc())
            .limit(50)
        ).all()
    return jsonify(
        {
            "ok": True,
            "topics": [
                {
                    "id": t.id,
                    "name": t.name,
                    "one_line": t.one_line,
                    "goal_type": t.goal_type,
                    "goal_label": prompts.goal_label(t.goal_type),
                    "concept_target": t.concept_target,
                    "status": t.status,
                    "has_map": bool(t.map_json),
                    "map_evidence_level": t.map_evidence_level,
                    "created_at": t.created_at.isoformat() if t.created_at else None,
                }
                for t in rows
            ],
        }
    )


@api_bp.post("/topics")
def create_topic():
    data = request.get_json(silent=True) or {}
    name = (data.get("name") or "").strip()
    if not name:
        return jsonify({"ok": False, "error": "请填主题名"}), 400
    goal = data.get("goal_type", "general") or "general"
    if goal not in prompts.goal_codes():
        goal = prompts.DEFAULT_GOAL
    # 本次地图生成多少个知识点（首次引导里选 10 / 20 / 30），建图按它裁剪
    try:
        concept_target = int(data.get("concept_target", 20) or 20)
    except (TypeError, ValueError):
        concept_target = 20
    concept_target = max(1, min(concept_target, 60))
    # 兼容老客户端仍传 time_budget：它只影响今日计划的时间预算，不再决定建图规模
    try:
        minutes = int(data.get("time_budget", 30) or 30)
    except (TypeError, ValueError):
        minutes = 30
    uid = g.get("uid", "")  # 数据隔离：新主题归属当前登录账号
    with deps.db() as s:
        denied = limits.topic_guard(s, uid, exempt=quota.is_exempt(s, uid))
        if denied:
            return denied
        t = Topic(
            id=new_id("tpc"),
            user_id=uid,
            name=name,
            one_line=data.get("one_line", "") or "",
            goal_type=goal,
            concept_target=concept_target,
        )
        s.add(t)
        s.flush()
        # 同步写学习者画像：目标 + 今日计划的时间预算（默认 30）
        prof = s.scalar(
            select(LearnerProfile).where(
                LearnerProfile.user_id == uid,
                LearnerProfile.topic_id == t.id,
            )
        )
        if prof is None:
            prof = LearnerProfile(user_id=uid, topic_id=t.id)
            s.add(prof)
        prof.goal_type = goal
        prof.time_budget = minutes
        s.commit()
        tid = t.id
    deps.bus().publish("topic.created", f"新建主题：{name}", actor="mainagent", topic_id=tid)
    return jsonify(
        {"ok": True, "topic_id": tid, "goal": goal, "concept_target": concept_target}
    )


@api_bp.post("/topics/<topic_id>/map")
def build_map(topic_id: str):
    """触发建图：入队而不是同步跑，前端靠活动流看进度。

    有真实 LLM 时走深挖：先分 8-10 个切面，再逐面并发要概念（带误解和验证问题）。
    """
    data = request.get_json(silent=True) or {}
    uid = g.get("uid", "")
    payload: dict[str, Any] = {"topic_id": topic_id, "user_id": uid}
    for key in ("facets", "per_facet", "concurrency", "concept_target", "force", "mode"):
        if key in data:
            payload[key] = data[key]

    # 建图是几十秒级的长任务，只允许入队。曾经支持的 sync=1 会绕过 queue_guard
    # 直接在请求线程里跑，既没有并发上限，也会拖住 web worker。
    with deps.db() as s:
        denied = limits.queue_guard(s, uid, exempt=quota.is_exempt(s, uid))
        if denied:
            return denied
        cas.enqueue(s, "map", payload, topic_id=topic_id, user_id=uid)
    deps.runtime().wake("map.requested", "请求生成领域地图", actor="mainagent", topic_id=topic_id)
    return jsonify({"ok": True, "queued": True})


# --------------------------------------------------------------------------
# 资料
# --------------------------------------------------------------------------


@api_bp.get("/sources")
def list_sources():
    topic_id = request.args.get("topic_id")
    with deps.db() as s:
        stmt = (
            select(Source)
            .where(Source.topic_id.in_(_owned_topic_ids(s)))
            .order_by(Source.created_at.desc())
            .limit(100)
        )
        if topic_id:
            stmt = stmt.where(Source.topic_id == topic_id)
        rows = s.scalars(stmt).all()
    return jsonify(
        {
            "ok": True,
            "sources": [
                {
                    "id": x.id,
                    "title": x.title,
                    "full_text_status": x.full_text_status,
                    "evidence_level": x.evidence_level,
                    "parse_error": x.parse_error,
                    "citation_count": x.citation_count,
                    "year": x.year,
                    "url": x.url,
                    "topic_id": x.topic_id,
                    "created_at": x.created_at.isoformat() if x.created_at else None,
                }
                for x in rows
            ],
        }
    )


@api_bp.post("/sources")
def upload_source():
    """上传一份资料 = 在学习舱新建一个专属主题。

    资料库的定位是「你的长文档读不完，系统读完给你建一门课」：资料提炼出的
    知识点、题库、面试素材都长在这个新主题里，和普通主题功能完全一致，
    区别只是知识来自这份资料而不是模型自己。

    因此这里**不接受**把资料塞进已有主题（曾经会静默归入当前选中主题，
    结果一份不相干的文件污染了整个主题的讲解与出题）。要合并多份资料，
    让它们各自成主题，由用户自己决定学哪个。
    """
    file = request.files.get("file")
    uid = g.get("uid", "")
    if file is None or not file.filename:
        return jsonify({"ok": False, "error": "没有上传文件"}), 400

    suffix = pathlib.Path(file.filename).suffix.lower()
    if suffix not in ALLOWED_EXT:
        return jsonify(
            {"ok": False, "error": f"只支持 txt / md 纯文本；收到的是 {suffix or '（无后缀）'}"}
        ), 400
    if (request.content_length or 0) > MAX_UPLOAD_BYTES:
        return jsonify(
            {"ok": False, "error": f"文件超过 {MAX_UPLOAD_BYTES // (1024 * 1024)}MB，先拆成几份再传"}
        ), 400

    cfg = deps.cfg()
    with deps.db() as s:
        denied = limits.queue_guard(s, uid, exempt=quota.is_exempt(s, uid))
        if denied:
            return denied
        denied = limits.topic_guard(s, uid, exempt=quota.is_exempt(s, uid))
        if denied:
            return denied
    sid = new_id("src")
    dest = cfg.upload_dir / f"{sid}{suffix}"
    file.save(dest)

    content_hash = ""
    try:
        content_hash = parser.sha256_of(dest)
    except OSError:
        pass

    # 同一份内容已经传过 → 直接复用，不再重复切分/抽取/造题（去重函数之前写好了却从没接线）
    with deps.db() as s:
        if content_hash:
            # 只在自己的主题里查重：命中别人的资料不能复用，也不能因
            # 「内容相同」被对方的存在影响（否则等于告诉他「有人传过」）。
            old = dedupe.find_source_by_hash(s, content_hash, g.get("uid", ""))
            if old is not None and _owned_source(s, old.id) is None:
                old = None
            if old is not None:
                try:
                    if dest.exists():
                        dest.unlink()
                except OSError:
                    pass
                old_topic = s.get(Topic, old.topic_id) if old.topic_id else None
                return jsonify(
                    {
                        "ok": True,
                        "source_id": old.id,
                        "reused": True,
                        "topic_id": old.topic_id,
                        "topic_name": old_topic.name if old_topic else None,
                        "topic_created": False,
                    }
                )

    with deps.db() as s:
        # 无条件按文件名新建一个专属主题：资料永远有自己的主题，
        # 不会混进旧主题，也不会影响别的主题的学习舱/题库/面试。
        created = _ensure_topic(s, _stem_name(file.filename), g.get("uid", ""))
        topic_id = created.id
        src = Source(
            id=sid,
            topic_id=topic_id,
            title=request.form.get("title") or _safe_name(file.filename),
            file_path=str(dest),
            mime=file.mimetype or "",
            content_hash=content_hash,
            evidence_level="E1",
            full_text_status="unknown",
        )
        s.add(src)
        s.commit()
        # 入队的是整条管道 book（解析→抽结论→归纳概念→更新地图→造题库→面试素材），
        # 不再只是 parse —— 之前解析完就断在那儿，资料对学习舱/题库/面试毫无影响
        cas.enqueue(
            s,
            "book",
            {"source_id": sid, "topic_id": topic_id, "per_concept": 3},
            topic_id=topic_id,
            user_id=uid,
        )
        created_name = created.name

    deps.runtime().wake(
        "source.uploaded", f"上传 {src.title}，已开始自动处理", actor="book", topic_id=topic_id
    )
    return jsonify(
        {
            "ok": True,
            "source_id": sid,
            "reused": False,
            "topic_id": topic_id,
            "topic_name": created_name,
            "topic_created": True,
        }
    )


@api_bp.get("/sources/<source_id>/passages")
def list_passages(source_id: str):
    limit = max(1, min(request.args.get("limit", 50, type=int) or 50, 200))
    with deps.db() as s:
        if _owned_source(s, source_id) is None:
            return jsonify({"ok": False, "error": "source 不存在"}), 404
        rows = (
            s.scalars(select(Passage).where(Passage.source_id == source_id).limit(limit)).all()
        )
    return jsonify(
        {
            "ok": True,
            "passages": [
                {"id": p.id, "locator": p.locator, "text": p.text, "tokens": p.tokens}
                for p in rows
            ],
        }
    )


@api_bp.post("/sources/<source_id>/extract")
def extract_source(source_id: str):
    """手动触发 claim 抽取（默认也可由 librarian 完成后自动入队）。"""
    try:
        limit = int((request.get_json(silent=True) or {}).get("limit", 5) or 5)
    except (TypeError, ValueError):
        limit = 5
    limit = max(1, min(limit, 20))
    uid = g.get("uid", "")
    with deps.db() as s:
        src = _owned_source(s, source_id)
        if src is None:
            return jsonify({"ok": False, "error": "source 不存在"}), 404
        denied = limits.queue_guard(s, uid, exempt=quota.is_exempt(s, uid))
        if denied:
            return denied
        cas.enqueue(
            s,
            "extract",
            {"source_id": source_id, "limit": limit},
            topic_id=src.topic_id,
            user_id=uid,
        )
        topic_id = src.topic_id
    deps.runtime().wake("extract.requested", "请求抽取 claim", actor="extractor", topic_id=topic_id)
    return jsonify({"ok": True, "queued": True})


@api_bp.get("/sources/<source_id>/progress")
def source_progress(source_id: str):
    """这份资料的处理进度：book 管道六阶段跑到第几步。

    前端靠它画步骤条 —— 与现有 pending_map / pending_quiz 一样的轮询范式，不新增机制。
    """
    with deps.db() as s:
        src = _owned_source(s, source_id)
        if src is None:
            return jsonify({"ok": False, "error": "source 不存在"}), 404
        rows = s.scalars(
            select(WorkItem)
            .where(WorkItem.kind == "book", WorkItem.topic_id == src.topic_id)
            .order_by(WorkItem.created_at.desc())
            .limit(50)
        ).all()
        item = next((w for w in rows if (w.payload or {}).get("source_id") == source_id), None)
        p = dict(item.payload or {}) if item else {}

        passages = len(
            s.scalars(select(Passage.id).where(Passage.source_id == source_id).limit(2000)).all()
        )
        claims = 0
        if src.topic_id:
            for c in s.scalars(select(Claim).where(Claim.topic_id == src.topic_id).limit(1000)).all():
                if source_id in (c.source_ids or []):
                    claims += 1

    state = item.state if item else "none"
    # book 管道把失败阶段记在 payload 里却把 work_item 标成 done：
    # 前端会把 state=done 显示成「六阶段全部完成」，这里要如实回报 failed。
    if state == "done" and (p.get("failed_phases") or []):
        state = "failed"

    return jsonify(
        {
            "ok": True,
            "source_id": source_id,
            "state": state,
            "phase": p.get("phase"),
            "phase_label": p.get("phase_label"),
            "phase_index": p.get("phase_index", 0),
            "phase_total": p.get("phase_total", 6),
            "phase_note": p.get("phase_note", ""),
            "done_phases": p.get("done_phases", []),
            "failed_phases": p.get("failed_phases", []),
            "error": (item.last_error if item else "") or "",
            "stats": {**(p.get("stats") or {}), "passages": passages, "claims": claims},
        }
    )


@api_bp.post("/sources/<source_id>/rerun")
def rerun_source(source_id: str):
    """单独重跑某个阶段（失败续跑 / 想重抽结论时用）。"""
    data = request.get_json(silent=True) or {}
    phase = data.get("phase") or ""
    uid = g.get("uid", "")
    with deps.db() as s:
        src = _owned_source(s, source_id)
        if src is None:
            return jsonify({"ok": False, "error": "source 不存在"}), 404
        denied = limits.queue_guard(s, uid, exempt=quota.is_exempt(s, uid))
        if denied:
            return denied
        cas.enqueue(
            s,
            "book",
            {
                "source_id": source_id,
                "topic_id": src.topic_id,
                "only": phase or None,
                "resume_from": None if phase else (data.get("resume_from") or None),
                "force": bool(data.get("force")),
                "per_concept": max(1, min(_as_int(data.get("per_concept"), 3), 5)),
            },
            topic_id=src.topic_id,
            user_id=uid,
        )
        topic_id = src.topic_id
    deps.runtime().wake("book.rerun", f"重跑阶段：{phase or '从失败处继续'}", actor="book", topic_id=topic_id)
    return jsonify({"ok": True, "queued": True})


@api_bp.delete("/sources/<source_id>")
def delete_source(source_id: str):
    with deps.db() as s:
        src = _owned_source(s, source_id)
        if src is None:
            return jsonify({"ok": False, "error": "source 不存在"}), 404
        # 不清 FTS 会留下"搜得到却没段落"的幽灵记录
        hybrid.drop_source_index(s, source_id)
        s.query(Passage).filter(Passage.source_id == source_id).delete()
        file_path = src.file_path
        s.delete(src)
        s.commit()

    # 磁盘文件一起删，别让 uploads 目录越堆越大
    if file_path:
        try:
            p = pathlib.Path(file_path)
            if p.is_file():
                p.unlink()
        except OSError:
            pass
    return jsonify({"ok": True})


@api_bp.get("/library/coverage")
def coverage():
    """资料库覆盖率：全文 / 仅摘要 / 失败，各多少。"""
    with deps.db() as s:
        rows = s.execute(
            select(Source.full_text_status, func.count())
            .where(Source.topic_id.in_(_owned_topic_ids(s)))
            .group_by(Source.full_text_status)
        ).all()
    return jsonify({"ok": True, "coverage": {k: v for k, v in rows}})
