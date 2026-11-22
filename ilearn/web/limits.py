"""运行时限流：SSE 流并发与后台作业排队。

waitress 的线程数有限（本机已调到 32），而每条 SSE 流会长期占住一个线程：
一个账号开满几十条流就能把全站拖死。这类限制不属于「体验额度」
（不按天重置、按瞬时并发算），所以单独放这里，用进程内计数实现 ——
单进程 waitress 下足够，多进程部署时每个进程各限一份，仍然是有效的兜底。

后台作业（上传/建图/重跑/造题）同理：队列是全局的，但发起人是单账号时
不应该让一个人排几十条任务把所有人的队列堵住。
"""

from __future__ import annotations

import threading
import time

from flask import jsonify

from ..db.models import WorkItem, WorkState

MAX_INPUT_CHARS = 4000        # 单条用户输入上限：额度按「次」算，不截断会被长文白嫖
MAX_LLM_STREAMS_PER_USER = 8   # 同时进行的流式生成（聊天/续写/面试）
MAX_LLM_STREAMS_EXEMPT = 32    # admin / quota_exempt：与 waitress 线程数对齐
MAX_ACTIVE_JOBS_PER_USER = 16  # 排队中 + 运行中的后台任务
MAX_ACTIVE_JOBS_EXEMPT = 64
MAX_TOPICS_PER_USER = 100      # 主题表只增不删：给自助账号一个总量上限
MAX_CONVERSATIONS_PER_USER = 200

_lock = threading.Lock()
_streams: dict[str, int] = {}


class StreamSlot:
    """一次流式生成的并发名额。release() 幂等，重复调用不会多减。"""

    __slots__ = ("uid", "_released")

    def __init__(self, uid: str) -> None:
        self.uid = uid
        self._released = False

    def release(self) -> None:
        if not self.uid:
            return
        with _lock:
            if self._released:
                return
            self._released = True
            cur = _streams.get(self.uid, 0) - 1
            if cur <= 0:
                _streams.pop(self.uid, None)
            else:
                _streams[self.uid] = cur


def acquire_llm_stream(uid: str, *, exempt: bool = False) -> StreamSlot | None:
    """占一条流式生成名额；超过并发上限返回 None（调用方回 429）。"""
    if not uid:
        return StreamSlot("")  # /api 已统一要求登录，这里只是兜底
    limit = MAX_LLM_STREAMS_EXEMPT if exempt else MAX_LLM_STREAMS_PER_USER
    with _lock:
        cur = _streams.get(uid, 0)
        if cur >= limit:
            return None
        _streams[uid] = cur + 1
    return StreamSlot(uid)


class _GuardedStream:
    """给响应生成器套一层「关闭即释放名额」。

    只在生成器自己的 finally 里释放是不够的：生成器如果在第一次 next() 之前
    就被关闭，函数体从未执行，finally 也不会跑，名额会永久泄漏。这里在
    __next__ / close 两个出口都释放（幂等，不会重复扣）。
    """

    __slots__ = ("_it", "_slot")

    def __init__(self, it, slot: StreamSlot) -> None:
        self._it = it
        self._slot = slot

    def __iter__(self):
        return self

    def __next__(self):
        try:
            return next(self._it)
        except BaseException:
            self._slot.release()
            raise

    def close(self) -> None:
        try:
            close = getattr(self._it, "close", None)
            if close is not None:
                close()
        finally:
            self._slot.release()


def guarded(gen, slot: StreamSlot) -> _GuardedStream:
    return _GuardedStream(gen, slot)


def stream_busy_payload() -> tuple:
    return (
        jsonify(
            {
                "ok": False,
                "error": "同时生成的任务太多了，请等当前回答结束后再试",
                "too_many_streams": True,
            }
        ),
        429,
    )


def active_jobs(session, uid: str) -> int:
    """该账号尚未结束（排队/运行中）的后台任务数。"""
    from sqlalchemy import func, select

    if not uid:
        return 0
    return int(
        session.scalar(
            select(func.count())
            .select_from(WorkItem)
            .where(
                WorkItem.user_id == uid,
                WorkItem.state.in_(
                    [WorkState.OPEN.value, WorkState.RUNNING.value]
                ),
            )
        )
        or 0
    )


def _count_rows(session, model, uid: str) -> int:
    from sqlalchemy import func, select

    return int(
        session.scalar(
            select(func.count()).select_from(model).where(model.user_id == uid)
        )
        or 0
    )


def topic_guard(session, uid: str, *, exempt: bool = False):
    """主题总量上限：主题创建本身不烧 token，但没有上限就能无限往库里堆。"""
    limit = MAX_TOPICS_PER_USER * 10 if exempt else MAX_TOPICS_PER_USER
    from ..db.models import Topic

    if _count_rows(session, Topic, uid) >= limit:
        return (
            jsonify(
                {
                    "ok": False,
                    "error": f"主题数量已达上限（{limit} 个），先删掉不再学的主题再建新的",
                    "too_many_topics": True,
                }
            ),
            403,
        )
    return None


def conversation_guard(session, uid: str, *, exempt: bool = False):
    """会话总量上限：空对话点一次建一个，不设上限会被无限刷。"""
    limit = MAX_CONVERSATIONS_PER_USER * 10 if exempt else MAX_CONVERSATIONS_PER_USER
    from ..db.models import Conversation

    if _count_rows(session, Conversation, uid) >= limit:
        return (
            jsonify(
                {
                    "ok": False,
                    "error": f"会话数量已达上限（{limit} 个），先删掉不需要的会话再新建",
                    "too_many_conversations": True,
                }
            ),
            403,
        )
    return None


def queue_guard(session, uid: str, *, exempt: bool = False):
    """入队前的排队上限检查：返回 None 放行，否则返回 429 响应。"""
    limit = MAX_ACTIVE_JOBS_EXEMPT if exempt else MAX_ACTIVE_JOBS_PER_USER
    if active_jobs(session, uid) >= limit:
        return (
            jsonify(
                {
                    "ok": False,
                    "error": "你还有太多后台任务在排队，等它们跑完再提交新的",
                    "too_many_jobs": True,
                }
            ),
            429,
        )
    return None


# ---------------------------------------------------------------- 写接口速率
# 客观题判分走本地规则、不烧模型，因此不占 char_budget、也不会触发预算熔断。
# 但没有速率上限就能被脚本无限提交判分/交卷，每条都落一行 Attempt，撑爆存储。
# 这里对这类「非模型写接口」加滑动窗口限流。
_rate_hits: dict[tuple[str, str], list[float]] = {}
_rate_lock = threading.Lock()
_RATE_MAX_KEYS = 5000


def rate_limited(uid: str, key: str, limit: int, window: float) -> bool:
    """滑动窗口限流：窗口 window 秒内超过 limit 次返回 True。

    进程内计数（与登录失败限流一致）；多进程部署各自计数，仍是有界兜底。
    """
    if not uid:
        return False
    now = time.time()
    k = (uid, key)
    with _rate_lock:
        arr = [t for t in _rate_hits.get(k, []) if now - t < window]
        if len(arr) >= limit:
            _rate_hits[k] = arr
            return True
        arr.append(now)
        _rate_hits[k] = arr
        # 防内存无限增长：先清过期键，再按插入顺序丢最旧
        if len(_rate_hits) > _RATE_MAX_KEYS:
            for kk in [k2 for k2, v in _rate_hits.items() if not v or now - v[-1] > window]:
                _rate_hits.pop(kk, None)
            while len(_rate_hits) > _RATE_MAX_KEYS:
                _rate_hits.pop(next(iter(_rate_hits)), None)
        return False


def grade_rate_guard(uid: str, *, exempt: bool = False):
    """判分/交卷的每用户速率上限：返回 None 放行，否则返回 429。"""
    if exempt:
        return None
    # 普通账号 1 分钟最多 30 次判分：正常刷题远够用，脚本灌 Attempt 会被限
    if rate_limited(uid, "grade", limit=30, window=60):
        return (
            jsonify(
                {
                    "ok": False,
                    "error": "作答提交太快了，请稍后再试",
                    "rate_limited": True,
                }
            ),
            429,
        )
    return None
