"""后台引擎：planner loop + worker 线程池。

Flask 是 WSGI、同步模型，所以这里用线程而不是 asyncio：

    planner loop  →  一条 daemon 线程（事件驱动 + 心跳兜底 + 防抖）
    worker pool    →  ThreadPoolExecutor，每个 worker 用 CAS 领一条活

引擎不 import flask，换 FastAPI / Quart 时原样复用。
"""

from __future__ import annotations

import threading
import time
import traceback
from concurrent.futures import Future, ThreadPoolExecutor
from typing import Any

from sqlalchemy import func, select

from ..config import Config
from ..db import new_session
from ..db.models import ReviewItem, Topic, WorkItem
from . import cas
from .events import EventBus

# work_item.kind → 负责的 agent（文档 4.1 的十个角色）
KIND_AGENT = {
    "parse": "librarian",
    "extract": "extractor",
    "map": "cartographer",
    "audit": "critic",
    "plan": "planner",
    "teach": "tutor",
    "quiz": "examiner",
    "interview": "interviewer",
    "report": "reporter",
    "book": "book",
    "chain": "termchain",
}
# 需要模型的任务类型：LLM 不可用时这些任务不能领，否则会领取→立刻失败
# → 重试 3 次→放弃，把用户的排队任务白白烧光。parse 是纯本地分块，可以跑。
LLM_KINDS = {k for k in KIND_AGENT if k != "parse"}

# 任务类型 → 用户看得懂的说法。事件流（最近活动）与后台任务浮层都读它，
# 避免把 cartographer / bank 这类内部代号暴露到界面上。
JOB_LABELS = {
    "book": "资料处理",
    "parse": "资料解析",
    "extract": "结论抽取",
    "map": "知识地图生成",
    "quiz": "题库生成",
    "chain": "术语图谱生成",
    "audit": "一致性审查",
    "plan": "学习计划",
    "teach": "学习舱讲解",
    "interview": "面试素材",
    "report": "报告生成",
}


class Runtime:
    def __init__(self, cfg: Config, bus: EventBus, llm: Any = None) -> None:
        self.cfg = cfg
        self.bus = bus
        self.llm = llm
        # 由装配层注入：按 user_id 选对应档位的 LLM（后台线程无 request context）
        self.llm_for_uid = None
        self.notify = threading.Event()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._pool = self._new_pool()
        self.rounds = 0
        self.last_round_at: float | None = None
        # 在飞任务数：planner 只认领空闲 worker 数，避免无界排队，
        # 同时不再阻塞在 wait() 上（长任务会把后续任务饿死）。
        self._inflight = 0
        self._inflight_lock = threading.Lock()
        self._pool_stopped = False
        self.last_guard_reason = ""

    # ---------------------------------------------------------------- 生命周期

    def _new_pool(self) -> ThreadPoolExecutor:
        return ThreadPoolExecutor(
            max_workers=max(1, self.cfg.engine.workers), thread_name_prefix="ilearn-w"
        )

    def start(self) -> None:
        if not self.cfg.engine.enabled:
            self.bus.publish("engine.disabled", "引擎未启用（engine.enabled=false）", actor="engine")
            return
        if self._thread and self._thread.is_alive():
            return
        # 停过一轮后再启动：旧的线程池已经 shutdown，拿去 submit 会
        # "cannot schedule new futures after shutdown"，后台任务从此全废。
        if self._pool_stopped:
            self._pool = self._new_pool()
            self._pool_stopped = False
        self._stop.clear()
        self.bus.cold_start_watermarks()
        # 启动后先跑一轮：重启前遗留的 running 任务、排队任务不用再干等
        # 一个心跳（默认 10 分钟）才被认领。
        self.notify.set()
        self._thread = threading.Thread(
            target=self.loop, name="ilearn-planner", daemon=True
        )
        self._thread.start()
        self.bus.publish(
            "engine.started",
            f"引擎启动 · heartbeat={self.cfg.engine.heartbeat_seconds}s "
            f"debounce={self.cfg.engine.debounce_seconds}s workers={self.cfg.engine.workers}",
            actor="engine",
        )

    def stop(self) -> None:
        self._stop.set()
        self.notify.set()
        self._pool.shutdown(wait=False, cancel_futures=True)
        self._pool_stopped = True
        self.bus.publish("engine.stopped", "引擎停止", actor="engine")

    def wake(self, kind: str = "user.wake", message: str = "", **kw) -> None:
        """边沿唤醒：资料解析完、答完题、critic 发现矛盾。"""
        if message:
            self.bus.publish(kind, message, **kw)
        self.notify.set()

    # ---------------------------------------------------------------- 主循环

    def loop(self) -> None:
        while not self._stop.is_set():
            try:
                # 边沿唤醒；心跳兜底防漏信号和卡死
                self.notify.wait(timeout=self.cfg.engine.heartbeat_seconds)
                self.notify.clear()
                if self._stop.is_set():
                    break
                time.sleep(self.cfg.engine.debounce_seconds)  # 合并突发事件
                if not self.guards():
                    continue
                self.plan_round()
            except Exception:  # noqa: BLE001 - 循环不能死
                self.bus.publish(
                    "engine.error", traceback.format_exc(limit=6), actor="engine", level="error"
                )
                time.sleep(self.cfg.engine.idle_sleep_seconds)

    def _llm_unavailable(self) -> bool:
        return (
            self.llm is not None
            and hasattr(self.llm, "available")
            and not self.llm.available
        )

    def guards(self) -> bool:
        """暂停 / 终态 / 无目标 / LLM 不可用 → 不跑这一轮。"""
        if not self.cfg.engine.enabled:
            self.last_guard_reason = "engine disabled"
            return False
        if self._llm_unavailable():
            # LLM 不可用时不跑需要模型的活，但仍允许本地任务（复习调度等）
            self.last_guard_reason = "llm unavailable（仅跑本地任务）"
        else:
            self.last_guard_reason = ""
        return True

    def plan_round(self) -> None:
        self.rounds += 1
        self.last_round_at = time.time()

        # 重启后捡回被抢走但没干完的活
        try:
            with new_session() as s:
                recovered = cas.reset_stale(s)
            if recovered:
                self.bus.publish("work.recovered", f"回收 {recovered} 条中断任务", actor="engine")
        except Exception:  # noqa: BLE001
            pass

        with self._inflight_lock:
            free = max(0, self.cfg.engine.workers - self._inflight)
        futures: list[Future] = []
        for _ in range(free):
            try:
                with new_session() as s:
                    item = cas.claim_work(
                        s,
                        worker=threading.current_thread().name,
                        skip_kinds=LLM_KINDS if self._llm_unavailable() else None,
                    )
                if not item:
                    break
            except Exception:  # noqa: BLE001
                break
            self.bus.publish(
                "work.claimed",
                f"{item.kind} → {KIND_AGENT.get(item.kind, '?')}",
                actor="engine",
                topic_id=item.topic_id,
                payload={"work_id": item.id, "kind": item.kind},
            )
            with self._inflight_lock:
                self._inflight += 1
            fut = self._pool.submit(
                self._run_work, item.id, item.kind, item.payload or {}, item.topic_id
            )
            fut.add_done_callback(self._work_done)
            futures.append(fut)

        # 不在这里 wait：book / chain 这类长任务动辄几分钟，阻塞 planner loop
        # 会让后面排队的图谱、建图任务一直饿着（F15-1 的异步任务积压）。
        # worker 结束由 _work_done 唤醒下一轮认领。

        # 没有新任务可领时，让 planner 决定下一步（骨架：只做复习调度统计）
        if not futures:
            self._idle_round()

    def _work_done(self, future: Future) -> None:
        with self._inflight_lock:
            self._inflight = max(0, self._inflight - 1)
        try:
            exc = future.exception()
            if exc:
                self.bus.publish("work.error", str(exc), actor="engine", level="error")
        except Exception:  # noqa: BLE001
            pass
        self.notify.set()

    # ---------------------------------------------------------------- 执行

    def _run_work(
        self, work_id: str, kind: str, payload: dict, topic_id: str | None = None
    ) -> None:
        agent_name = KIND_AGENT.get(kind)
        if not agent_name:
            self._fail(work_id, f"未知任务类型 {kind}")
            return
        try:
            from ..agents.registry import get_agent
            from ..agents.base import AgentContext

            # 后台任务按主题的归属账号选 LLM：自助注册用户不会蹭到主档位的 key
            # 优先用入队时记录的归属：术语图谱这类任务不挂主题，必须显式带 user_id，
            # 否则 profile_for("") 会把管理员的任务也打到 guest 档（更慢、更费）。
            uid = str((payload or {}).get("user_id") or "")
            tid = topic_id or (payload or {}).get("topic_id")
            if not uid and tid:
                try:
                    with new_session() as s:
                        topic = s.get(Topic, tid)
                        uid = (topic.user_id if topic else "") or ""
                except Exception:  # noqa: BLE001 - 归属查不到时按 guest 档处理
                    uid = ""
            # 后台任务的模型调用也要带上归属，账本才能区分是哪个账号烧的 token
            from ..llm.client import set_usage_context

            set_usage_context(user_id=uid, kind=f"work/{kind}", profile="")
            llm = self.llm_for_uid(uid) if self.llm_for_uid else self.llm
            # 六阶段管道 / 术语图谱这类后台任务，推理型端点常常 120s 还没吐首字节。
            # 用任务专用副本放宽读超时并关掉重试：只影响本任务，不改全局配置，
            # 也不会像原来那样 3×120s 空等后把整个阶段判失败。
            # 建图不同：它要并发调很多次，偶尔会撞上网关 429，需要重试而不是一次就放弃。
            if kind in ("book", "chain", "map", "quiz"):
                import dataclasses

                from ..llm.client import OpenAICompatClient

                if isinstance(llm, OpenAICompatClient):
                    # 题库一次要吐 3~6 道带选项/判据的 JSON，120 秒很容易不够：
                    # 超时后还会整批重试，实测能把一次造题拖成二十多分钟。
                    # quiz 单独放宽到 240 秒、只重试 1 次（429 仍会退避重试）。
                    llm = OpenAICompatClient(
                        dataclasses.replace(
                            llm.cfg,
                            timeout=240 if kind == "quiz" else 300,
                            max_retries=(
                                4 if kind == "map"
                                else (1 if kind == "quiz" else 0)
                            ),
                        )
                    )
            ctx = AgentContext(cfg=self.cfg, bus=self.bus, llm=llm)
            # ctx 是每个任务新建的一次性对象：缓存键按 id(ctx) 记，
            # 一旦缓存就只增不减，后台跑久了会把 Agent + client 全留在内存里。
            agent = get_agent(agent_name, ctx, cache=False)
            # 长任务续租：并发闸门会故意让建图慢下来，跑过 30 分钟就可能被
            # reset_stale 当成死任务重排，导致同一主题被建两遍。执行期间每
            # 分钟刷一次 updated_at，等它真死了（进程没了）才允许回收。
            stop_lease = threading.Event()

            def _lease() -> None:
                while not stop_lease.wait(60):
                    try:
                        with new_session() as s:
                            cas.touch_work(s, work_id)
                    except Exception:  # noqa: BLE001 - 续租失败不打断任务
                        pass

            threading.Thread(
                target=_lease, name=f"ilearn-lease-{work_id[-6:]}", daemon=True
            ).start()
            try:
                result = agent.run({"work_id": work_id, **payload})
            finally:
                stop_lease.set()
            # agent 用 {"ok": False} 报业务失败而没抛异常时，以前会被 _done()
            # 当成功收尾：任务不会重试，用户只看到一个「完成」却没有产物。
            if isinstance(result, dict) and result.get("ok") is False:
                raise RuntimeError(str(result.get("error") or "任务返回失败"))
            self._done(work_id, kind, agent_name, result)
        except Exception as exc:  # noqa: BLE001
            # 事件文案直接决定用户在「最近活动」里能看懂什么：用中文任务名，
            # 不要暴露 cartographer / bank 这类内部角色名。
            from ..llm.client import RateLimitError

            self.bus.publish(
                "work.error",
                f"{JOB_LABELS.get(kind, kind)}失败：{exc}",
                actor=agent_name or "engine",
                level="error",
                payload={
                    "work_id": work_id,
                    "rate_limited": isinstance(exc, RateLimitError),
                    "trace": traceback.format_exc(limit=6),
                },
            )
            self._fail(work_id, str(exc))

    def _done(
        self, work_id: str, kind: str, agent_name: str, result: dict | None
    ) -> None:
        try:
            with new_session() as s:
                cas.finish_work(s, work_id)
        except Exception:  # noqa: BLE001
            pass
        self.bus.publish(
            "work.done",
            f"{JOB_LABELS.get(kind, kind)}完成",
            actor=agent_name,
            payload=result or {},
        )
        self.notify.set()  # 写回即唤醒下一轮，形成闭环

    def _fail(self, work_id: str, error: str) -> None:
        """失败重试有上限，否则坏任务会每轮唤醒、无限循环烧钱。"""
        try:
            with new_session() as s:
                item = s.get(WorkItem, work_id)
                if item is not None and item.attempts >= 3:
                    self.bus.publish(
                        "work.abandoned",
                        f"{JOB_LABELS.get(item.kind, item.kind)}重试 3 次仍失败，已放弃",
                        actor="engine",
                        level="error",
                        payload={"work_id": work_id, "error": error[:300]},
                    )
                    cas.finish_work(s, work_id, error)
                else:
                    cas.requeue_work(s, work_id, error)
        except Exception:  # noqa: BLE001
            pass

    def _idle_round(self) -> None:
        """无排队任务时的一轮：只做本地调度统计，不烧 LLM。"""
        try:
            with new_session() as s:
                due = s.scalar(
                    select(func.count())
                    .select_from(ReviewItem)
                    .where(ReviewItem.state == "active")
                )
                pending = s.scalar(
                    select(func.count())
                    .select_from(WorkItem)
                    .where(WorkItem.state == "open")
                )
        except Exception:  # noqa: BLE001
            return
        self.bus.publish(
            "engine.idle",
            f"空闲 · 到期复习 {due or 0} · 排队任务 {pending or 0}",
            actor="engine",
            level="debug",
            payload={"due_reviews": due or 0, "pending_work": pending or 0},
        )

    # ---------------------------------------------------------------- 状态

    def status(self) -> dict[str, Any]:
        return {
            "enabled": self.cfg.engine.enabled,
            "running": bool(self._thread and self._thread.is_alive()),
            "rounds": self.rounds,
            "last_round_at": self.last_round_at,
            "guard_reason": self.last_guard_reason,
            "workers": self.cfg.engine.workers,
        }
