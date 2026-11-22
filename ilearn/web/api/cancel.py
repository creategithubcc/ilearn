"""流式生成的「停止」注册表。

前端点「停止」时：① abort 掉 fetch（本地不再收）；② POST /api/stop 带上同一个
request_id。流式循环每来一个分片就查一次，命中就 break —— 上游连接随即关闭，
后面的 token 不会再生成（只 abort fetch 是做不到的：服务端还在跑）。
"""

from __future__ import annotations

import threading
import time

from flask import g, has_request_context, jsonify, request

from . import api_bp

# 「当前账号:request_id」→ 取消时刻；不加账号前缀时别人猜到 id 就能掐断你的流式生成
_cancelled: dict[str, float] = {}
_lock = threading.Lock()
TTL = 300.0  # 5 分钟没被查过就清掉，避免无限增长


def _scoped(request_id: str) -> str:
    uid = ""
    if has_request_context():
        uid = str(g.get("uid", "") or "")
    return f"{uid}:{request_id}"


def mark_cancelled(request_id: str) -> None:
    if not request_id:
        return
    with _lock:
        _cancelled[_scoped(str(request_id))] = time.time()
        _reap_locked()


def is_cancelled(request_id: str | None, uid: str | None = None) -> bool:
    """流式生成器里已经没有 request context，要显式传入请求开始时捕获的 uid。

    否则 _scoped() 会拿到空 uid，永远查不到 /api/stop 登记的取消标记。
    """
    if not request_id:
        return False
    key = f"{uid}:{request_id}" if uid is not None else _scoped(str(request_id))
    with _lock:
        return key in _cancelled


def _reap_locked() -> None:
    now = time.time()
    for k, t in list(_cancelled.items()):
        if now - t > TTL:
            _cancelled.pop(k, None)


@api_bp.post("/stop")
def stop_stream():
    data = request.get_json(silent=True) or {}
    rid = data.get("request_id") or request.args.get("request_id")
    mark_cancelled(rid)
    return jsonify({"ok": True, "cancelled": bool(rid)})
