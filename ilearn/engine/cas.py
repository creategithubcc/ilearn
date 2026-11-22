"""CAS 抢占：状态在 DB 不在内存。

多 worker 同时抢同一条任务时，靠 `UPDATE ... WHERE state='open'` 的 rowcount
判定谁抢到 —— 多进程、重启恢复都天然可用（文档 5.3）。
"""

from __future__ import annotations

from sqlalchemy import select, update

from ..db.models import WorkItem, WorkState


def claim_work(
    session,
    kind: str | None = None,
    worker: str = "w0",
    skip_kinds: set[str] | None = None,
) -> WorkItem | None:
    """抢一条 open 的 work_item；抢不到返回 None。

    不再只看前 20 条：并发抢的时候前 20 条可能刚好都被别人抢走，
    这一轮就空手而归，排在第 21 条之后的任务会一直饿着。
    这里按创建时间顺序遍历全部候选，抢到一条就停。候选一次性取回：
    循环里会 commit，流式游标在 commit 后可能失效，不能边迭代边提交。
    """
    stmt = select(WorkItem).where(WorkItem.state == WorkState.OPEN.value)
    if kind:
        stmt = stmt.where(WorkItem.kind == kind)
    if skip_kinds:
        stmt = stmt.where(WorkItem.kind.notin_(sorted(skip_kinds)))
    stmt = stmt.order_by(WorkItem.created_at.asc())

    for item in session.scalars(stmt).all():
        res = session.execute(
            update(WorkItem)
            .where(WorkItem.id == item.id, WorkItem.state == WorkState.OPEN.value)
            .values(state=WorkState.RUNNING.value, worker=worker)
        )
        if res.rowcount == 1:
            session.commit()
            session.refresh(item)
            return item
    return None


def set_progress(
    session,
    item_id: str,
    done: int,
    total: int,
    note: str = "",
    percent: float | None = None,
) -> None:
    """更新任务进度。失败/竞争都无妨：进度只是给人看的，不影响任务本身。

    percent 是给「单次长调用、拿不到 done/total」的任务用的（术语谱系按
    模型已吐出的字数估算百分比）；不传就按 done/total 画。
    """
    prog: dict = {
        "done": max(0, int(done)),
        "total": max(1, int(total)),
        "note": (note or "")[:80],
    }
    if percent is not None:
        prog["percent"] = max(0, min(100, int(round(percent))))
    session.execute(
        update(WorkItem).where(WorkItem.id == item_id).values(progress_json=prog)
    )
    session.commit()


def finish_work(session, item_id: str, error: str | None = None) -> None:
    session.execute(
        update(WorkItem)
        .where(WorkItem.id == item_id)
        .values(
            state=WorkState.FAILED.value if error else WorkState.DONE.value,
            last_error=(error or "")[:2000],
        )
    )
    session.commit()


def requeue_work(session, item_id: str, error: str = "") -> None:
    """失败重试：回到 open，attempts +1。"""
    session.execute(
        update(WorkItem)
        .where(WorkItem.id == item_id)
        .values(
            state=WorkState.OPEN.value,
            attempts=WorkItem.attempts + 1,
            last_error=error[:2000],
            worker="",
        )
    )
    session.commit()


def reset_stale(session, older_than_minutes: int = 30) -> int:
    """重启后把别人抢走但没干完的活捡回来。"""
    from datetime import timedelta

    from ..db.base import utcnow
    from ..db.models import WorkItem as W

    cutoff = utcnow() - timedelta(minutes=older_than_minutes)
    res = session.execute(
        update(W)
        .where(W.state == WorkState.RUNNING.value, W.updated_at < cutoff)
        .values(state=WorkState.OPEN.value, worker="")
    )
    session.commit()
    return res.rowcount


def touch_work(session, item_id: str) -> None:
    """续租：长任务执行期间定期刷新 updated_at。

    否则任务跑过 reset_stale 的 30 分钟阈值后会被当成「死任务」重新入队，
    同一个主题会被并发建两遍。
    """
    from ..db.base import utcnow

    session.execute(
        update(WorkItem)
        .where(WorkItem.id == item_id, WorkItem.state == WorkState.RUNNING.value)
        .values(updated_at=utcnow())
    )
    session.commit()


def enqueue(
    session,
    kind: str,
    payload: dict | None = None,
    topic_id: str | None = None,
    user_id: str | None = None,
) -> WorkItem:
    """入队。user_id 只用于「我的后台任务」展示；执行时的账号归属仍看 payload。"""
    from ..db.base import new_id

    item = WorkItem(
        id=new_id("wrk"),
        kind=kind,
        payload=payload or {},
        topic_id=topic_id,
        user_id=user_id,
    )
    session.add(item)
    session.commit()
    return item


def pending_counts(session, topic_id: str | None = None) -> dict[str, int]:
    """返回 {'parse:open': 3, 'extract:running': 1} 这样的计数。

    topic_id 用于「这个主题还差多少任务」——不限主题时是全局队列。
    """
    stmt = select(WorkItem.kind, WorkItem.state).where(
        WorkItem.state.in_([WorkState.OPEN.value, WorkState.RUNNING.value])
    )
    if topic_id:
        stmt = stmt.where(WorkItem.topic_id == topic_id)
    rows = session.execute(stmt).all()
    out: dict[str, int] = {}
    for kind, state in rows:
        key = f"{kind}:{state}"
        out[key] = out.get(key, 0) + 1
    return out
