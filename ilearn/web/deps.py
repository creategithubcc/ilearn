"""从 app.extensions 里取共享对象的小工具。

LLM 分流：进程内维护两套 client / AgentContext（main / guest），
按「当前账号是否免额度」选择，见 profile_for()。
"""

from __future__ import annotations

import dataclasses
from contextlib import contextmanager

from flask import current_app, g

from ..agents.base import AgentContext
from ..config import Config
from ..db import new_session
from ..engine import EventBus, Runtime
from ..llm.client import LLMClient

MAIN = "main"
GUEST = "guest"


def profile_for(uid: str) -> str:
    """按账号判定用哪套 LLM：admin / quota_exempt → main，其余（含自助注册）→ guest。

    不依赖 request context，后台引擎线程也能调用。复用与额度豁免完全相同的标记，
    因此不需要改 user 表结构。
    """
    if not uid:
        return GUEST
    from ..db.models import User

    s = new_session()
    try:
        user = s.get(User, uid)
        exempt = bool(user and (user.is_admin or user.quota_exempt))
    finally:
        s.close()
    return MAIN if exempt else GUEST


def profile() -> str:
    """当前请求的 LLM 档位，缓存到 g，一个请求最多查一次库。"""
    name = g.get("llm_profile")
    if name is None:
        name = profile_for(g.get("uid", ""))
        g.llm_profile = name
    return name


def cfg() -> Config:
    return current_app.extensions["ilearn"]["cfg"]


def bus() -> EventBus:
    return current_app.extensions["ilearn"]["bus"]


def runtime() -> Runtime:
    return current_app.extensions["ilearn"]["runtime"]


def has_override() -> bool:
    """本次请求是否带上了用户自己的 API 配置（只在 g 里，请求结束即失效）。"""
    return bool(g.get("llm_override"))


def llm_config():
    """当前账号实际生效的 LLMConfig。

    有 X-Ilearn-LLM 时用 dataclasses.replace 复制一份默认配置再覆盖 —— 是副本，
    绝不改动全局 cfg.llm / cfg.llm_guest，所以不会影响任何其他账号或后续请求。
    reasoning_effort 固定 none：第三方端点大多不认识这个参数，发了会 400。
    """
    ext = current_app.extensions["ilearn"]
    ov = g.get("llm_override")
    if not ov:
        return ext["configs"][profile()]
    conf = g.get("llm_override_config")
    if conf is None:
        base = ext["configs"][profile()]
        conf = dataclasses.replace(
            base,
            provider="openai",
            base_url=ov["base_url"],
            model=ov["model"] or base.model,
            api_key=ov["api_key"],
            reasoning_effort="none",
        )
        g.llm_override_config = conf
    return conf


def llm() -> LLMClient:
    ext = current_app.extensions["ilearn"]
    if not has_override():
        return ext["llms"][profile()]
    client = g.get("llm_override_client")
    if client is None:
        from ..llm.client import build_llm

        client = build_llm(llm_config())
        g.llm_override_client = client
    return client


def ctx() -> AgentContext:
    ext = current_app.extensions["ilearn"]
    if not has_override():
        return ext["ctxs"][profile()]
    context = g.get("llm_override_ctx")
    if context is None:
        context = AgentContext(cfg=cfg(), bus=bus(), llm=llm())
        g.llm_override_ctx = context
    return context


def llm_model() -> str:
    """当前账号实际使用的模型名（写用量账本用，不能写死主配置的 model）。"""
    return llm_config().model


def llm_for(uid: str) -> LLMClient:
    return current_app.extensions["ilearn"]["llms"][profile_for(uid)]


def ctx_for(uid: str) -> AgentContext:
    return current_app.extensions["ilearn"]["ctxs"][profile_for(uid)]


def session():
    return new_session()


@contextmanager
def db():
    """带事务的会话：正常 commit，异常 rollback，一定 close。"""
    s = new_session()
    try:
        yield s
        s.commit()
    except Exception:
        s.rollback()
        raise
    finally:
        s.close()


def reload_llm():
    """改完 base_url / api_key 立刻重建两套 client —— 不用重启进程。

    ext 里的 llm / ctxs / runtime 引用都要换；Agent 缓存按 ctx 身份缓存，重建后清空。
    返回主配置 client，供 /api/settings 的响应使用。
    """
    from ..agents.registry import clear_cache
    from ..llm.client import build_llm

    ext = current_app.extensions["ilearn"]
    config = ext["cfg"]
    clients = {
        MAIN: build_llm(config.llm),
        GUEST: build_llm(config.llm_guest),
    }
    ext["llms"] = clients
    ext["configs"] = {MAIN: config.llm, GUEST: config.llm_guest}
    for name, context in ext["ctxs"].items():
        context.llm = clients[name]
    runtime = ext.get("runtime")
    if runtime is not None:
        runtime.llm = clients[MAIN]
    clear_cache()
    return clients[MAIN]


def agent(name: str):
    from ..agents.registry import get_agent

    # 自带配置的 ctx 是每请求临时对象：不能进全局 Agent 缓存
    # （缓存键按 id(ctx) 计算，既会无限增长，也可能把别人的 key 串给下一个请求）
    return get_agent(name, ctx(), cache=not has_override())
