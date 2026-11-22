"""系统类接口：健康检查、引擎状态、SSE 活动流、设置。"""

from __future__ import annotations

import json
import queue
import time

from flask import Response, g, jsonify, request, stream_with_context

from .. import deps
from ..auth import extract_token, verify_token
from ...db.models import User
from ...llm.client import is_public_base_url
from . import api_bp


def _admin_only():
    """仅管理员可访问；返回 (用户对象, None) 或 (None, 错误响应)。"""
    uid = verify_token(extract_token())
    if not uid:
        return None, (jsonify({"ok": False, "error": "未授权"}), 401)
    with deps.db() as s:
        me = s.get(User, uid)
    if not me or not me.is_admin:
        return None, (jsonify({"ok": False, "error": "只有管理员可访问"}), 403)
    return me, None


def _is_admin() -> bool:
    """只判身份、不返回错误响应：用于 /api/status 的分级输出。"""
    uid = verify_token(extract_token()) or ""
    if not uid:
        return False
    with deps.db() as s:
        me = s.get(User, uid)
    return bool(me and me.is_admin)


@api_bp.get("/health")
def health():
    return jsonify({"ok": True, "service": "ilearn"})


@api_bp.get("/status")
def status():
    """系统状态分级输出：管理员看全库计数与配置，普通用户只看自己的数据。

    以前这里无管理员判断，任意登录账号都能拿到全库计数、DB 地址和两套默认端点。
    """
    rt = deps.runtime()
    from sqlalchemy import func, select

    from ...db.models import Claim, Concept, Passage, Source, Topic
    from ...engine import cas, scheduler

    admin = _is_admin()
    uid = g.get("uid", "")
    with deps.db() as s:
        if admin:
            counts = {
                "topics": s.scalar(select(func.count()).select_from(Topic)) or 0,
                "sources": s.scalar(select(func.count()).select_from(Source)) or 0,
                "passages": s.scalar(select(func.count()).select_from(Passage)) or 0,
                "concepts": s.scalar(select(func.count()).select_from(Concept)) or 0,
                "claims": s.scalar(select(func.count()).select_from(Claim)) or 0,
                "reviews_due": scheduler.due_count(s, user_id=uid),
            }
            pending = cas.pending_counts(s)
        else:
            owned = select(Topic.id).where(Topic.user_id == uid)
            own_src = select(Source.id).where(Source.topic_id.in_(owned))
            counts = {
                "topics": s.scalar(
                    select(func.count()).select_from(Topic).where(Topic.user_id == uid)
                ) or 0,
                "sources": s.scalar(
                    select(func.count()).select_from(Source).where(Source.topic_id.in_(owned))
                ) or 0,
                "passages": s.scalar(
                    select(func.count())
                    .select_from(Passage)
                    .where(Passage.source_id.in_(own_src))
                ) or 0,
                "concepts": s.scalar(
                    select(func.count()).select_from(Concept).where(Concept.topic_id.in_(owned))
                ) or 0,
                "claims": s.scalar(
                    select(func.count()).select_from(Claim).where(Claim.topic_id.in_(owned))
                ) or 0,
                "reviews_due": scheduler.due_count(s, user_id=uid),
            }
            pending = {}

    cfg = deps.cfg()
    llm_now = deps.llm_config()
    # 普通账号只需要状态灯：引擎汇总、全库计数、DB 信息一律不给（F14-11）
    payload: dict = {
        "ok": True,
        # 只回运行状态。端点、模型名、档位分流属于后端配置，公开接口一律不给
        "llm": {
            "api_key_set": bool(llm_now.api_key),
            "available": bool(getattr(deps.llm(), "available", True)),
            "custom": deps.has_override(),
        },
    }
    if admin:
        payload["engine"] = {**rt.status(), "pending": sum(pending.values())}
        payload["counts"] = counts
        payload["db"] = {
            "dialect": "sqlite" if cfg.is_sqlite else "mysql",
            "url": _mask(cfg.db_url),
        }
    return jsonify(payload)


# 任务类型 → 用户看得懂的说法。定义在 engine 层，事件流和这里共用一份。
from ...engine.runtime import JOB_LABELS  # noqa: E402


@api_bp.get("/jobs")
def jobs():
    """我的后台任务：任意页面都能查到「刚才那次造题/解析还在不在跑」。

    队列本身是全局的（所有账号共用一个 worker 池），这里按 work_item.user_id
    收口；本次改动之前入队的历史任务没有 user_id，退化成按主题归属判断，
    避免老任务凭空消失。
    """
    from datetime import timedelta

    from sqlalchemy import and_, or_, select

    from ...db.base import utcnow
    from ...db.models import Topic, WorkItem, WorkState

    uid = g.get("uid", "")
    if not uid:
        return jsonify({"ok": False, "error": "未登录"}), 401

    owned = select(Topic.id).where(Topic.user_id == uid)
    mine = or_(
        WorkItem.user_id == uid,
        and_(WorkItem.user_id.is_(None), WorkItem.topic_id.in_(owned)),
    )
    live_states = [WorkState.OPEN.value, WorkState.RUNNING.value]

    with deps.db() as s:
        live = s.scalars(
            select(WorkItem)
            .where(WorkItem.state.in_(live_states), mine)
            .order_by(WorkItem.created_at.asc())
            .limit(50)
        ).all()
        # 最近两分钟内结束的任务：用来在任意页面提示「造题完成了」，不用用户自己回原页刷新
        cutoff = utcnow() - timedelta(minutes=2)
        recent = s.scalars(
            select(WorkItem)
            .where(
                WorkItem.state.in_([WorkState.DONE.value, WorkState.FAILED.value]),
                WorkItem.updated_at >= cutoff,
                mine,
            )
            .order_by(WorkItem.updated_at.desc())
            .limit(8)
        ).all()
        tids = {w.topic_id for w in list(live) + list(recent) if w.topic_id}
        names = {}
        if tids:
            for t in s.scalars(select(Topic).where(Topic.id.in_(tids))):
                names[t.id] = t.name

    def row(w):
        err = (w.last_error or "")[:200]
        # 网关限流（429）单独标出来：前端会弹一次「稍后再试 / 可自行部署」，
        # 而不是把一排任务显示成普通失败。
        low = err.lower()
        return {
            "id": w.id,
            "kind": w.kind,
            "label": JOB_LABELS.get(w.kind, w.kind),
            "state": w.state,
            "topic_id": w.topic_id or "",
            "topic_name": names.get(w.topic_id or "", ""),
            "attempts": w.attempts or 0,
            "error": err,
            "rate_limited": "429" in err or "限流" in err or "rate limit" in low,
            "progress": w.progress_json or None,
            "created_at": w.created_at.isoformat() if w.created_at else "",
        }

    items = [row(w) for w in live]
    running = sum(1 for w in live if w.state == WorkState.RUNNING.value)
    return jsonify(
        {
            "ok": True,
            "items": items,
            "recent": [row(w) for w in recent],
            "counts": {
                "running": running,
                "queued": len(items) - running,
                "total": len(items),
            },
        }
    )


def _mask(url: str) -> str:
    if "://" not in url:
        return url
    scheme, rest = url.split("://", 1)
    if "@" in rest:
        rest = "***@" + rest.split("@", 1)[1]
    return f"{scheme}://{rest}"


# --------------------------------------------------------------------------
# SSE：过程记录 / 活动流
# --------------------------------------------------------------------------


@api_bp.get("/events/stream")
def events_stream():
    """活动流（管理员）：事件是全库的，普通账号订阅会看到别人的主题与任务。"""
    _me, err = _admin_only()
    if err:
        return err
    bus = deps.bus()
    q = bus.subscribe()
    since = request.args.get("since", 0, type=int)
    topic_id = request.args.get("topic_id") or None

    def gen():
        try:
            for item in bus.history(topic_id=topic_id, since=since, limit=50):
                yield _sse(item)
            last_ping = time.time()
            while True:
                try:
                    item = q.get(timeout=15)
                    # 历史按 topic 过滤了，实时推流也必须过滤，否则订阅 A 主题
                    # 仍会收到 B 主题的事件（隔离在订阅侧等于没做）。
                    if topic_id and item.get("topic_id") not in (None, topic_id):
                        continue
                    yield _sse(item)
                    last_ping = time.time()
                except queue.Empty:
                    # 心跳注释，防止中间层掐掉空闲连接
                    if time.time() - last_ping > 15:
                        yield ": ping\n\n"
                        last_ping = time.time()
        except GeneratorExit:
            pass
        finally:
            bus.unsubscribe(q)

    return Response(
        stream_with_context(gen()),
        mimetype="text/event-stream",
        headers={
            "Cache-Control": "no-cache, no-transform",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",  # nginx 关缓冲
        },
    )


def _sse(item: dict) -> str:
    # 统一用 message 事件名，业务 kind 留在 data 里：否则标准 EventSource.onmessage
    # 永远收不到 topic.created / work.done 这些事件（孤儿消息）
    return (
        f"id: {item.get('seq', 0)}\n"
        "event: message\n"
        f"data: {json.dumps(item, ensure_ascii=False)}\n\n"
    )


@api_bp.get("/events")
def events_history():
    _me, err = _admin_only()
    if err:
        return err
    bus = deps.bus()
    since = request.args.get("since", 0, type=int)
    limit = max(1, min(request.args.get("limit", 100, type=int) or 100, 200))
    topic_id = request.args.get("topic_id") or None
    return jsonify({"ok": True, "events": bus.history(topic_id=topic_id, since=since, limit=limit)})


# --------------------------------------------------------------------------
# 设置
# --------------------------------------------------------------------------


@api_bp.get("/settings")
def get_settings():
    me, err = _admin_only()
    if err:
        return err
    cfg = deps.cfg()
    return jsonify(
        {
            "ok": True,
            "data_dir": str(cfg.data_dir),
            "db_url": _mask(cfg.db_url),
            "llm": {
                "provider": cfg.llm.provider,
                "base_url": cfg.llm.base_url,
                "model": cfg.llm.model,
                "api_key_set": bool(cfg.llm.api_key),
                "temperature": cfg.llm.temperature,
                # 前端用它回填下拉框；不返回的话每次保存都会把思考档位写回默认值
                "reasoning_effort": cfg.llm.reasoning_effort,
            },
            "llm_guest": {
                "provider": cfg.llm_guest.provider,
                "base_url": cfg.llm_guest.base_url,
                "model": cfg.llm_guest.model,
                "api_key_set": bool(cfg.llm_guest.api_key),
                "temperature": cfg.llm_guest.temperature,
            },
            "engine": {
                "enabled": cfg.engine.enabled,
                "heartbeat_seconds": cfg.engine.heartbeat_seconds,
                "debounce_seconds": cfg.engine.debounce_seconds,
                "workers": cfg.engine.workers,
            },
        }
    )


@api_bp.post("/llm/test")
def llm_test():
    """连通性自检：拿当前（或临时）配置发一个最小请求。

    profile=self 测用户自己随 X-Ilearn-LLM 头带过来的配置，任意登录用户可用；
    这份 key 只活在当前请求里，不写盘、不写库、不进日志。其余档位仍限管理员。
    """
    import dataclasses
    import time

    from ...config import LLMConfig
    from ...llm.client import LLMError, build_llm

    data = request.get_json(silent=True) or {}
    which = data.get("profile")
    if which == "self":
        if not g.get("uid"):
            return jsonify({"ok": False, "error": "未登录"}), 401
        if not deps.has_override():
            return jsonify({"ok": False, "error": "请先填写并启用自己的模型配置"}), 400
        cfg_llm = deps.llm_config()
    else:
        _me, err = _admin_only()
        if err:
            return err
        # profile=guest 时测第二套（自助注册账号用的档位），否则测主配置
        which = deps.GUEST if which == deps.GUEST else deps.MAIN
        base = deps.cfg().llm_guest if which == deps.GUEST else deps.cfg().llm
        override = {k: v for k, v in (data.get("llm") or {}).items() if v not in (None, "")}
        override.pop("api_key", None)  # 自带 key 只走 X-Ilearn-LLM 请求头，不接受请求体
        if override.get("base_url") and not is_public_base_url(override["base_url"]):
            return jsonify({
                "ok": False,
                "error": "临时 base_url 指向内网地址；确需自托管内网端点请设 ILEARN_ALLOW_PRIVATE_LLM=1",
            }), 400
        cfg_llm = LLMConfig(**{**dataclasses.asdict(base), **override})

    client = build_llm(cfg_llm)
    if getattr(client, "name", "") != "openai":
        return jsonify(
            {
                "ok": False,
                "provider": cfg_llm.provider,
                "error": "provider 不是 openai（填了 api_key 才会走真实模型）",
            }
        )

    t0 = time.time()
    try:
        reply = client.complete("只回复两个字：OK", max_tokens=16)
    except LLMError as exc:
        return jsonify({"ok": False, "model": cfg_llm.model, "error": str(exc)[:300]})
    except Exception as exc:  # noqa: BLE001 - 端点可能返回各种怪东西
        return jsonify({"ok": False, "model": cfg_llm.model, "error": f"{type(exc).__name__}: {exc}"[:300]})
    latency = int((time.time() - t0) * 1000)

    json_ok = False
    try:
        got = client.complete_json('输出 JSON：{"ok":true}', default=None)
        # 能解析出 JSON 对象就算支持：批量出题和判分都靠它
        json_ok = isinstance(got, dict)
    except Exception:  # noqa: BLE001
        json_ok = False

    return jsonify(
        {
            "ok": True,
            "profile": which,
            "model": cfg_llm.model,
            "base_url": cfg_llm.base_url,
            "latency_ms": latency,
            "reply": (reply or "")[:120],
            "json_mode": json_ok,
        }
    )


def _validate_settings(data: dict) -> str | None:
    """管理员配置入参校验：格式 / 范围不对的配置不该等运行时才炸。

    管理员仍是可信运维，但 base_url 统一走公网校验，避免配置变成持久的内网跳板；
    确需内网端点时由运维在环境里显式打开 ILEARN_ALLOW_PRIVATE_LLM。
    """
    llm = data.get("llm")
    if llm is not None:
        if not isinstance(llm, dict):
            return "llm 配置必须是对象"
        provider = str(llm.get("provider") or "")
        if provider and provider not in ("openai", "dashscope"):
            return "provider 只支持 openai / dashscope"
        base_url = str(llm.get("base_url") or "").strip()
        if base_url:
            if not base_url.startswith(("http://", "https://")):
                return "base_url 必须是 http(s) 地址"
            if not is_public_base_url(base_url, resolve_dns=False):
                return (
                    "base_url 指向内网 / 本机地址；自托管内网端点请在服务环境里设 "
                    "ILEARN_ALLOW_PRIVATE_LLM=1 后再保存"
                )
        if len(str(llm.get("model") or "")) > 200:
            return "model 名称过长"
        if llm.get("temperature") not in (None, ""):
            try:
                t = float(llm["temperature"])
            except (TypeError, ValueError):
                return "temperature 必须是数字"
            if not 0 <= t <= 2:
                return "temperature 必须在 0~2 之间"
        if llm.get("reasoning_effort") not in (None, "", "low", "medium", "high", "none"):
            return "reasoning_effort 只支持 low / medium / high / none"
    eng = data.get("engine")
    if eng is not None:
        if not isinstance(eng, dict):
            return "engine 配置必须是对象"
        for key, lo, hi in (
            ("heartbeat_seconds", 1, 3600),
            ("debounce_seconds", 0, 600),
            ("workers", 1, 32),
        ):
            if eng.get(key) not in (None, ""):
                try:
                    v = float(eng[key])
                except (TypeError, ValueError):
                    return f"{key} 必须是数字"
                if not lo <= v <= hi:
                    return f"{key} 必须在 {lo}~{hi} 之间"
        if "enabled" in eng and not isinstance(eng["enabled"], bool):
            return "enabled 必须是布尔值"
    return None


@api_bp.post("/settings")
def update_settings():
    me, err = _admin_only()
    if err:
        return err
    cfg = deps.cfg()
    data = request.get_json(silent=True) or {}
    invalid = _validate_settings(data)
    if invalid:
        return jsonify({"ok": False, "error": invalid}), 400
    llm_data = data.get("llm") or {}
    # 系统密钥只能由服务端 EnvironmentFile 注入：这里不接收 api_key。
    # 以前 setattr(cfg.llm, "api_key", ...) 会让某个用户在页面填的 key 常驻全局内存，
    # 并随 reload_llm() 影响所有账号；用户自带密钥现在只走 X-Ilearn-LLM 请求头。
    for key in ("provider", "base_url", "model", "temperature", "reasoning_effort"):
        if key in llm_data and llm_data[key] not in (None, ""):
            val = llm_data[key]
            if key == "temperature":
                # 前端可能把 "0.3" 传成字符串；引擎里按数值用，必须显式转
                try:
                    val = float(val)
                except (TypeError, ValueError):
                    val = cfg.llm.temperature
            setattr(cfg.llm, key, val)
    eng = data.get("engine") or {}
    # 数值字段必须 cast：heartbeat_seconds 写成 "600" 会让引擎每轮在
    # time.sleep / range 里 TypeError，整个后台循环静默空转。
    for key, cast in (
        ("heartbeat_seconds", int),
        ("debounce_seconds", float),
        ("workers", int),
    ):
        if key in eng and eng[key] not in (None, ""):
            try:
                setattr(cfg.engine, key, cast(float(eng[key])))
            except (TypeError, ValueError):
                pass
    if "enabled" in eng:
        cfg.engine.enabled = bool(eng["enabled"])
    cfg.save()
    llm_now = deps.reload_llm()
    deps.bus().publish(
        "settings.updated",
        f"设置已更新 · LLM={llm_now.name}"
        + (f"/{cfg.llm.model}" if cfg.llm.model else ""),
        actor="system",
    )
    return jsonify({"ok": True, "llm": llm_now.name, "available": bool(getattr(llm_now, "available", True))})
