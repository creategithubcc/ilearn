"""事件总线：过程记录 + SSE 数据源 + 事件水位线。

三件事合一：
  1. 每条事件落 `event` 表（幂等水位线，冷启动不重放历史）
  2. 广播给内存订阅者（SSE 连接各持一个 Queue）
  3. 给 planner loop 当唤醒信号
"""

from __future__ import annotations

import queue
import threading
from typing import Any

from sqlalchemy import func, select

from ..db import new_session
from ..db.base import new_id
from ..db.models import Event


class EventBus:
    def __init__(self, fanout_size: int = 200) -> None:
        self._subs: set[queue.Queue] = set()
        self._lock = threading.Lock()
        self._fanout_size = fanout_size
        self._watermarks: dict[str, int] = {}
        self._wm_lock = threading.Lock()
        # 每个订阅者累计被丢弃的帧数，用于给慢消费者发 stream.gap。
        # 计数与「丢最旧 + 塞 gap」要互斥，否则多个发布线程会算错 dropped 值。
        self._drops: dict[queue.Queue, int] = {}
        self._drop_lock = threading.Lock()

    # ---------------- 订阅 ----------------

    def subscribe(self) -> queue.Queue:
        q: queue.Queue = queue.Queue(maxsize=self._fanout_size)
        with self._lock:
            self._subs.add(q)
        return q

    def unsubscribe(self, q: queue.Queue) -> None:
        with self._lock:
            self._subs.discard(q)
            self._drops.pop(q, None)

    # ---------------- 发布 ----------------

    def publish(
        self,
        kind: str,
        message: str = "",
        *,
        actor: str = "system",
        topic_id: str | None = None,
        level: str = "info",
        payload: dict | None = None,
    ) -> Event | None:
        evt = Event(
            id=new_id("evt"),
            kind=kind,
            actor=actor,
            topic_id=topic_id,
            level=level,
            message=message,
            payload=payload or {},
        )
        try:
            with new_session() as s:
                s.add(evt)
                s.commit()
                seq = evt.seq
                eid, ecreated = evt.id, evt.created_at
        except Exception:  # noqa: BLE001 - DB 挂了也不能让引擎循环崩掉
            return None

        item = {
            "seq": seq,
            "id": eid,
            "kind": kind,
            "actor": actor,
            "topic_id": topic_id,
            "level": level,
            "message": message,
            "payload": payload or {},
            "created_at": ecreated.isoformat() if ecreated else None,
        }
        self._fanout(item)
        return evt

    def _fanout(self, item: dict[str, Any]) -> None:
        with self._lock:
            subs = list(self._subs)
        for q in subs:
            try:
                q.put_nowait(item)
            except queue.Full:
                # 慢消费者丢最旧一条保证不断流，但必须让对端知道「中间断了」：
                # 塞一条 stream.gap，调用方据此回退到 /api/events 重新拉历史
                with self._drop_lock:
                    dropped = self._drops.get(q, 0) + 1
                    self._drops[q] = dropped
                    try:
                        q.get_nowait()
                    except queue.Empty:
                        # 消费者刚好把队列读空：这一帧没被丢，无需补 gap
                        continue
                    try:
                        q.put_nowait(
                            {
                                **item,
                                "kind": "stream.gap",
                                "dropped": dropped,
                                "message": f"活动流有 {dropped} 条事件被丢弃，请重新拉取历史",
                            }
                        )
                    except queue.Full:
                        # 并发发布线程在 get/put 之间又填满了队列：
                        # 不能把 queue.Full 抛回业务代码，下一条 gap 会补上提示。
                        pass

    # ---------------- 查询 ----------------

    def history(
        self, topic_id: str | None = None, since: int = 0, limit: int = 100
    ) -> list[dict[str, Any]]:
        with new_session() as s:
            stmt = select(Event).where(Event.seq > since)
            if topic_id:
                stmt = stmt.where(Event.topic_id == topic_id)
            if since:
                # 断点续传：从 since 往后按时间顺序补齐
                rows = list(s.scalars(stmt.order_by(Event.seq.asc()).limit(limit)))
            else:
                # 首次拉取：用户要看的是**最近**的 N 条，不是建库以来的最旧 N 条
                rows = list(
                    reversed(list(s.scalars(stmt.order_by(Event.seq.desc()).limit(limit))))
                )
        return [
            {
                "seq": r.seq,
                "id": r.id,
                "kind": r.kind,
                "actor": r.actor,
                "topic_id": r.topic_id,
                "level": r.level,
                "message": r.message,
                "payload": r.payload or {},
                "created_at": r.created_at.isoformat() if r.created_at else None,
            }
            for r in rows
        ]

    # ---------------- 水位线（文档 5.4） ----------------

    def cold_start_watermarks(self) -> None:
        """冷启动把水位线初始化到当前最大值，防止历史事件重放。"""
        try:
            with new_session() as s:
                rows = s.execute(
                    select(Event.kind, func.max(Event.seq)).group_by(Event.kind)
                ).all()
        except Exception:  # noqa: BLE001
            return
        with self._wm_lock:
            for kind, mx in rows:
                self._watermarks[kind] = int(mx or 0)
