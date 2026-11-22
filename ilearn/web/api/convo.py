"""多会话对话：会话列表 + 消息持久化 + 多轮上下文。

此前 /api/chat 是无状态的：每轮独立问答、刷新即丢、没有历史。
这里把会话与消息落库，多轮靠 tutor.answer(history=...) 接上前文。
"""

from __future__ import annotations

import time

from flask import current_app, g, jsonify, request
from sqlalchemy import delete, select

from ...db.base import new_id, utcnow
from ...db.models import ChatMessage, Conversation
from ...llm.client import RateLimitError
from .. import deps, limits, quota
from . import api_bp
from .cancel import is_cancelled

MAX_HISTORY = 40  # 通用对话要长记忆：多带历史轮次，配合 messages 数组做多轮上下文

# 学习舱的会话用 mode="study" 标记（见 api/study.py::_study_conversation）。
# 它和「对话」页不是同一类东西：学习舱按主题自动建、按术语分段讲解，
# 出现在对话列表里既干扰阅读，也容易被误删。这里统一排除。
STUDY_MODE = "study"


def _conv_json(c: Conversation, preview: str = "") -> dict:
    return {
        "id": c.id,
        "title": c.title or "新对话",
        "topic_id": c.topic_id,
        "mode": c.mode,
        "message_count": c.message_count or 0,
        "updated_at": c.updated_at.isoformat() if c.updated_at else None,
        "preview": preview,
    }


def _msg_json(m: ChatMessage) -> dict:
    return {
        "id": m.id,
        "role": m.role,
        "content": m.content or "",
        "mode": m.mode or "",
        "meta": m.meta_json or {},
        "created_at": m.created_at.isoformat() if m.created_at else None,
    }


def _owned_conv(s, cid: str):
    """只取属于当前登录账号的**通用对话**会话。

    别人的会话一律当作不存在（404）；学习舱会话（mode=study）同样不认 ——
    否则拿到 id 就能从对话页往学习舱里发消息、翻学习舱的历史。
    """
    uid = g.get("uid", "")
    if not uid:
        return None
    return s.scalar(
        select(Conversation).where(
            Conversation.id == cid,
            Conversation.user_id == uid,
            Conversation.mode != STUDY_MODE,
        )
    )


@api_bp.get("/conversations")
def list_conversations():
    uid = g.get("uid", "")
    with deps.db() as s:
        rows = s.scalars(
            select(Conversation)
            .where(
                Conversation.user_id == uid,
                # 学习舱的会话不混进「对话」列表
                Conversation.mode != STUDY_MODE,
            )
            .order_by(Conversation.updated_at.desc())
            .limit(50)
        ).all()
        out = []
        for c in rows:
            last = s.scalars(
                select(ChatMessage)
                .where(ChatMessage.conversation_id == c.id)
                .order_by(ChatMessage.created_at.desc())
                .limit(1)
            ).first()
            out.append(_conv_json(c, (last.content[:60] if last else "")))
    return jsonify({"ok": True, "conversations": out})


@api_bp.post("/conversations")
def create_conversation():
    data = request.get_json(silent=True) or {}
    uid = g.get("uid", "")
    with deps.db() as s:
        denied = limits.conversation_guard(s, uid, exempt=quota.is_exempt(s, uid))
        if denied:
            return denied
        mode = str(data.get("mode") or "deep")[:32]
        if mode == STUDY_MODE:  # 学习舱会话只由学习舱创建，对话页不能伪造
            mode = "deep"
        c = Conversation(
            id=new_id("cnv"),
            title=(data.get("title") or "").strip()[:80],
            topic_id=data.get("topic_id") or None,
            mode=mode,
            user_id=uid,
        )
        s.add(c)
        s.commit()
        out = _conv_json(c)
    return jsonify({"ok": True, "conversation": out})


@api_bp.patch("/conversations/<cid>")
def update_conversation(cid: str):
    data = request.get_json(silent=True) or {}
    with deps.db() as s:
        c = _owned_conv(s, cid)
        if not c:
            return jsonify({"ok": False, "error": "会话不存在"}), 404
        if data.get("title"):
            c.title = str(data["title"]).strip()[:80]
        if data.get("mode") and str(data["mode"]) != STUDY_MODE:
            c.mode = str(data["mode"])[:32]
        if "topic_id" in data:
            c.topic_id = data.get("topic_id") or None
        s.commit()
        out = _conv_json(c)
    return jsonify({"ok": True, "conversation": out})


@api_bp.delete("/conversations/<cid>")
def delete_conversation(cid: str):
    with deps.db() as s:
        c = _owned_conv(s, cid)
        if not c:
            return jsonify({"ok": False, "error": "会话不存在"}), 404
        s.execute(delete(ChatMessage).where(ChatMessage.conversation_id == cid))
        s.delete(c)
        s.commit()
    return jsonify({"ok": True})


@api_bp.get("/conversations/<cid>/messages")
def list_messages(cid: str):
    with deps.db() as s:
        c = _owned_conv(s, cid)
        if not c:
            return jsonify({"ok": False, "error": "会话不存在"}), 404
        rows = s.scalars(
            select(ChatMessage)
            .where(ChatMessage.conversation_id == cid)
            .order_by(ChatMessage.created_at.asc())
        ).all()
        info = {
            "id": c.id,
            "title": c.title or "新对话",
            "mode": c.mode,
            "topic_id": c.topic_id,
        }
        msgs = [_msg_json(m) for m in rows]
    return jsonify({"ok": True, "conversation": info, "messages": msgs})


@api_bp.post("/conversations/<cid>/send")
def send_message(cid: str):
    """一轮对话：存用户消息 → 带历史调导师 → 存回复 → 记账。"""
    data = request.get_json(silent=True) or {}
    # 额度按「次」算：输入不截断的话，一次超长提问能顶很多次调用
    text = (data.get("message") or "").strip()[: limits.MAX_INPUT_CHARS]
    if not text:
        return jsonify({"ok": False, "error": "消息为空"}), 400
    uid = g.get("uid", "")

    with deps.db() as s:
        c = _owned_conv(s, cid)
        if not c:
            return jsonify({"ok": False, "error": "会话不存在"}), 404
        mode = str(data.get("mode") or c.mode or "deep")[:32]
        if mode == STUDY_MODE:  # study 是学习舱专用标记，通用对话不能占用
            mode = "deep"
        topic_id = c.topic_id
        rows = s.scalars(
            select(ChatMessage)
            .where(ChatMessage.conversation_id == cid)
            .order_by(ChatMessage.created_at.desc())
            .limit(MAX_HISTORY)
        ).all()
        history = [{"role": m.role, "content": m.content} for m in reversed(rows)]

        s.add(
            ChatMessage(
                id=new_id("msg"), conversation_id=cid, role="user", content=text, mode=mode
            )
        )
        if not c.title:
            c.title = text[:24]
        c.mode = mode
        c.message_count = (c.message_count or 0) + 1
        c.last_message_at = utcnow()
        s.commit()

    started = time.time()
    try:
        # 通用对话：不检索资料、不加引用约束，就是正常大模型聊天（带长记忆）。
        # mode 决定回答风格：quick 限 3 句 120 字，deep 结构化深讲。
        answer = (
            deps.agent("tutor").answer_general(question=text, history=history, mode=mode) or ""
        )
    except Exception as exc:  # 模型挂了也要把错误落进对话，别留白
        answer = f"（模型调用失败：{exc}）"
    elapsed = int((time.time() - started) * 1000)

    with deps.db() as s:
        s.add(
            ChatMessage(
                id=new_id("msg"),
                conversation_id=cid,
                role="assistant",
                content=answer,
                mode="general",
                meta_json={"latency_ms": elapsed},
            )
        )
        c = _owned_conv(s, cid)
        if c:
            c.message_count = (c.message_count or 0) + 1
            c.last_message_at = utcnow()
        # 模型调用账本由 llm 客户端统一记录（含 user_id / 档位），此处不再重复写
        s.commit()

    deps.bus().publish("chat.answered", f"[general] {text[:40]}", actor="tutor")
    return jsonify(
        {
            "ok": True,
            "route": "general",
            "answer": answer,
            "latency_ms": elapsed,
        }
    )


@api_bp.post("/conversations/<cid>/messages/<mid>/resume")
def resume_message_stream(cid: str, mid: str):
    """一键继续：把切页/断线时被打断的回答接着写完。

    中断时服务端已把已生成部分落库（meta.interrupted=True）。这里以同一条消息为
    目标：带着它已经写出的部分再次请求模型，让它从断点续写，完成后**原地更新**
    这条消息 —— 不新增消息、不重复提问。
    """
    import json as _json

    from flask import Response

    uid = g.get("uid", "")
    with deps.db() as s:
        c = _owned_conv(s, cid)
        if not c:
            return jsonify({"ok": False, "error": "会话不存在"}), 404
        msg = s.get(ChatMessage, mid)
        if msg is None or msg.conversation_id != cid or msg.role != "assistant":
            return jsonify({"ok": False, "error": "消息不存在"}), 404
        meta = dict(msg.meta_json or {})
        if not meta.get("interrupted"):
            return jsonify({"ok": False, "error": "这条回答是完整的，不需要继续"}), 400
        later = s.scalar(
            select(ChatMessage.id)
            .where(
                ChatMessage.conversation_id == cid,
                ChatMessage.created_at > msg.created_at,
            )
            .limit(1)
        )
        if later:
            # 只支持续写最新一条：后面已经有新对话了，续写旧回答没有意义
            return jsonify({"ok": False, "error": "只能继续最新一条被中断的回答"}), 400
        partial = msg.content or ""
        mode = msg.mode or c.mode or "deep"
        rows = s.scalars(
            select(ChatMessage)
            .where(ChatMessage.conversation_id == cid)
            .order_by(ChatMessage.created_at.asc())
        ).all()
        hist = [
            {"role": m.role, "content": m.content}
            for m in rows
            if m.id != mid and m.role in ("user", "assistant") and (m.content or "").strip()
        ]
    qidx = -1
    for i in range(len(hist) - 1, -1, -1):
        if hist[i]["role"] == "user":
            qidx = i
            break
    if qidx < 0:
        return jsonify({"ok": False, "error": "找不到对应的提问"}), 400
    question = hist[qidx]["content"]
    prior = hist[:qidx]

    tutor = deps.agent("tutor")
    messages = tutor.general_messages(question=question, history=prior, mode=mode)
    if partial.strip():
        messages.append({"role": "assistant", "content": partial})
        messages.append({
            "role": "user",
            "content": "（上一条回答因页面切换被中断。请从断点处继续写：不要重复已写内容，不要重新开头，直接续写。）",
        })
    try:
        llm = tutor.require_llm()
    except Exception as exc:  # noqa: BLE001
        return jsonify({"ok": False, "error": str(exc)}), 500
    app = current_app._get_current_object()

    def _persist(cont: str, ok: bool, elapsed: int) -> None:
        """续写结果接在原文后面；失败/又中断也保留能接上的部分。"""
        try:
            with app.app_context(), deps.db() as s:
                m = s.get(ChatMessage, mid)
                if m is None:
                    return
                m.content = (partial + cont) if cont else partial
                m.meta_json = {
                    **(m.meta_json or {}),
                    "interrupted": not ok,
                    "continued": True,
                    "latency_ms": elapsed,
                }
                s.commit()
        except Exception:  # noqa: BLE001 - 落库失败不拖垮这次续写
            pass

    # 一条流会长期占住 waitress 的一个线程：单账号并发开满会拖垮全站。
    # 放在所有可能 4xx/5xx 的检查之后，失败请求不占名额。
    with deps.db() as s:
        exempt = quota.is_exempt(s, uid)
    slot = limits.acquire_llm_stream(uid, exempt=exempt)
    if slot is None:
        return limits.stream_busy_payload()

    def gen():
        import time as _time

        started = _time.time()
        parts: list[str] = []
        err: str | None = None
        rate_limited = False
        try:
            try:
                yield "event: meta\ndata: {}\n\n"
                for piece in llm.stream_chat(messages):
                    parts.append(piece)
                    yield f"data: {_json.dumps({'delta': piece}, ensure_ascii=False)}\n\n"
            except GeneratorExit:
                # 又切页了：把已经续上的部分接回原消息，保持原样可再次继续
                _persist("".join(parts), False, int((_time.time() - started) * 1000))
                raise
            except Exception as exc:  # noqa: BLE001
                err = str(exc)
                rate_limited = isinstance(exc, RateLimitError)
            elapsed = int((_time.time() - started) * 1000)
            _persist("".join(parts), not err, elapsed)
            payload = {
                "ok": not err,
                "content": partial + "".join(parts),
                "rate_limited": rate_limited,
                "latency_ms": elapsed,
            }
            if err:
                payload["error"] = err
            yield f"event: done\ndata: {_json.dumps(payload, ensure_ascii=False)}\n\n"
        finally:
            slot.release()

    return Response(
        limits.guarded(gen(), slot),
        mimetype="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@api_bp.post("/conversations/<cid>/stream")
def send_message_stream(cid: str):
    """流式对话：SSE 逐段推送，最后一条 done 事件带完整结果。

    前端用 fetch + ReadableStream 读（EventSource 只支持 GET）。
    用户消息和历史在 generator 外同步做完；模型回复在流结束后落库，
    中途断开也要落（try/finally）。
    """
    import json as _json
    import time as _time

    from flask import Response

    data = request.get_json(silent=True) or {}
    text = (data.get("message") or "").strip()[: limits.MAX_INPUT_CHARS]
    if not text:
        return jsonify({"ok": False, "error": "消息为空"}), 400
    uid = g.get("uid", "")

    rid = data.get("request_id") or ""

    with deps.db() as s:
        c = _owned_conv(s, cid)
        if not c:
            return jsonify({"ok": False, "error": "会话不存在"}), 404
        mode = str(data.get("mode") or c.mode or "deep")[:32]
        if mode == STUDY_MODE:  # study 是学习舱专用标记，通用对话不能占用
            mode = "deep"
        topic_id = c.topic_id
        rows = s.scalars(
            select(ChatMessage)
            .where(ChatMessage.conversation_id == cid)
            .order_by(ChatMessage.created_at.desc())
            .limit(MAX_HISTORY)
        ).all()
        history = [{"role": m.role, "content": m.content} for m in reversed(rows)]
        s.add(
            ChatMessage(
                id=new_id("msg"), conversation_id=cid, role="user", content=text, mode=mode
            )
        )
        if not c.title:
            c.title = text[:24]
        c.mode = mode
        c.message_count = (c.message_count or 0) + 1
        c.last_message_at = utcnow()
        s.commit()

    tutor = deps.agent("tutor")
    # 通用对话：多轮 messages（system + 历史 + 本轮），不检索资料。
    # mode 真正传进 system：快问限字数，深讲走结构 —— 不再只是存个字段。
    messages = tutor.general_messages(question=text, history=history, mode=mode)
    try:
        llm = tutor.require_llm()
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 500

    app = current_app._get_current_object()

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
        # GeneratorExit 不是 Exception（它继承 BaseException），客户端断开时不会被
        # 下面的 except Exception 接住。之前因此把「半截回答」当成完整回答记账，
        # interrupted 恒为 False。这里单独标记。
        disconnected = False
        try:
            # meta 首帧也放进 try：首帧刚发出就断连时同样要走到 finally 落库，
            # 否则用户消息已入库、助手回复永远缺失，聊天页刷新是「有问无答」。
            yield f"event: meta\ndata: {_json.dumps({'route': mode}, ensure_ascii=False)}\n\n"
            for piece in llm.stream_chat(messages):
                # 前端点了「停止」：立刻收手，不再往下生成（省 token）。
                # 必须显式传 uid：生成器里请求上下文已销毁，is_cancelled 内部的
                # _scoped() 会拿到空 uid，永远查不到 /api/stop 登记的取消标记。
                if is_cancelled(rid, uid):
                    stopped = True
                    break
                parts.append(piece)
                yield f"data: {_json.dumps({'delta': piece}, ensure_ascii=False)}\n\n"
        except GeneratorExit:
            # 客户端断开：先标记，再原样抛出 —— 不能吞掉，否则 WSGI 会报
            # "generator ignored GeneratorExit"。finally 里仍会把已生成部分落库。
            disconnected = True
            raise
        except Exception as exc:
            err = str(exc)
            rate_limited = isinstance(exc, RateLimitError)
        finally:
            slot.release()
            # 不管流完没完成都落库：断了也留半截，刷新看得见。
            # generator 收尾时请求上下文已关闭，要手动 push 应用上下文。
            # 注意 finally 里不能 yield（客户端断开时会抛 GeneratorExit）。
            if err:
                full = f"（模型调用失败：{err}）"
            elif parts:
                full = "".join(parts)
            elif disconnected:
                # 首帧刚发出就断连：留一条明确的中断记录，别让会话停在「有问无答」
                full = "（回答被中断，未生成内容）"
            else:
                full = ""
            elapsed = int((_time.time() - started) * 1000)
            try:
                with app.app_context(), deps.db() as s:
                    s.add(
                        ChatMessage(
                            id=new_id("msg"),
                            conversation_id=cid,
                            role="assistant",
                            content=full,
                            mode=mode,
                            meta_json={
                                "latency_ms": elapsed,
                                "interrupted": bool(disconnected or (err and parts)),
                                "stopped": stopped,
                            },
                        )
                    )
                    cc = s.get(Conversation, cid)
                    if cc:
                        cc.message_count = (cc.message_count or 0) + 1
                        cc.last_message_at = utcnow()
                    # 模型调用账本由 llm 客户端统一记录（流式结束/中断都会记）
                    s.commit()
                with app.app_context():
                    deps.bus().publish(
                        "chat.answered",
                        f"[{mode}]{'（已停止）' if stopped else ''} {text[:40]}",
                        actor="tutor",
                        topic_id=topic_id,
                    )
            except Exception:  # noqa: BLE001 - 落库失败不能把这次生成拖崩
                pass
        yield f"event: done\ndata: {_json.dumps({'ok': not err, 'stopped': stopped, 'answer': full, 'rate_limited': rate_limited, 'latency_ms': elapsed}, ensure_ascii=False)}\n\n"

    return Response(
        limits.guarded(gen(), slot),
        mimetype="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
