"""Flask 装配层 —— 唯一与 Web 框架耦合的地方。

换 FastAPI / Quart 只需重写这一层：engine / agents / llm / retrieval 都不用动。
"""

from __future__ import annotations

import base64
import json
import os
import threading
import time
from urllib.parse import urlparse

from flask import Flask, g, jsonify, request
from sqlalchemy import func, select
from werkzeug.exceptions import RequestEntityTooLarge

from ..agents.base import AgentContext
from ..config import Config
from ..db import init_db, new_session
from ..db.base import new_id
from ..engine import EventBus, Runtime
from ..db.models import Artifact, Concept, LLMUsage, Question, ReviewItem, Source, Topic, User
from ..llm import build_llm
from ..llm.client import (
    BudgetExceeded,
    LLMError,
    RateLimitError,
    bind_budget_reserver,
    bind_usage_checker,
    bind_usage_recorder,
    is_public_base_url,
    set_usage_context,
)
from . import deps
from .api import api_bp
from .auth import extract_token, verify_token
from .views import views_bp

# 认证豁免清单：鉴权拦截与归属守卫共用一份，避免两边漂移
AUTH_PREFIX = "/api/auth/"
AUTH_EXEMPT = frozenset({"/api/health"})


def create_app(cfg: Config | None = None, start_engine: bool = True) -> Flask:
    cfg = cfg or Config.load()
    init_db(cfg)

    app = Flask(
        __name__,
        template_folder="templates",
        static_folder="static",
        static_url_path="/static",
    )
    app.config["SECRET_KEY"] = cfg.secret_key
    # Flask 3 起 JSON_AS_ASCII 已被移除；不设这个开关中文会序列化成 \uXXXX
    app.json.ensure_ascii = False
    # 上传大小上限（兜底：接口里还有一次显式检查，好给中文报错）
    app.config["MAX_CONTENT_LENGTH"] = 20 * 1024 * 1024
    # 改模板/静态文件立刻生效，不用重启进程（否则调试界面要反复杀进程）
    app.config["TEMPLATES_AUTO_RELOAD"] = True
    app.config["SEND_FILE_MAX_AGE_DEFAULT"] = 0
    app.jinja_env.trim_blocks = True
    app.jinja_env.lstrip_blocks = True
    app.jinja_env.auto_reload = True

    # 静态资源缓存击穿：文件内容一变 URL 就变，改完前端立刻生效（免 Brower 端缓存干扰）
    @app.context_processor
    def _asset_version_ctx():
        def asset_version(name: str) -> str:
            try:
                return str(int(os.path.getmtime(os.path.join(app.static_folder or "static", name))))
            except OSError:
                return "0"

        return {"asset_version": asset_version}

    bus = EventBus()
    # 两套 LLM：main 给管理员/免额度账号，guest 给自助注册账号。
    # 每套一个固定的 AgentContext，registry 按 ctx 身份缓存 Agent，天然不会串号。
    llms = {
        deps.MAIN: build_llm(cfg.llm),
        deps.GUEST: build_llm(cfg.llm_guest),
    }
    ctxs = {
        name: AgentContext(cfg=cfg, bus=bus, llm=client)
        for name, client in llms.items()
    }
    runtime = Runtime(cfg, bus, llms[deps.MAIN])

    ext = {
        "cfg": cfg,
        "bus": bus,
        "llms": llms,
        "ctxs": ctxs,
        "configs": {deps.MAIN: cfg.llm, deps.GUEST: cfg.llm_guest},
        "runtime": runtime,
    }
    app.extensions["ilearn"] = ext
    # 后台线程没有 request context，用闭包捕获 ext 直接按 uid 选 client
    runtime.llm_for_uid = lambda uid: ext["llms"][deps.profile_for(uid)]

    app.register_blueprint(api_bp, url_prefix="/api")
    app.register_blueprint(views_bp)

    # ---------------------------------------------------------------- 调用账本
    # 由 llm 客户端在每一次真实模型调用后回调：后台任务与所有端点都不会漏记。
    def _record_llm_usage(row: dict) -> None:
        uid = row.get("user_id") or ""
        prompt_chars = int(row.get("prompt_chars") or 0)
        reply_chars = int(row.get("reply_chars") or 0)
        try:
            with new_session() as s:
                profile = row.get("profile") or ""
                if uid and not profile:
                    u = s.get(User, uid)
                    profile = (
                        "main" if u is not None and (u.is_admin or u.quota_exempt) else "guest"
                    )
                s.add(
                    LLMUsage(
                        id=new_id("llm"),
                        model=row.get("model") or "",
                        kind=row.get("kind") or "chat",
                        user_id=uid,
                        profile=profile,
                        reasoning_effort=row.get("reasoning_effort") or "",
                        latency_ms=int(row.get("latency_ms") or 0),
                        prompt_chars=prompt_chars,
                        reply_chars=reply_chars,
                        ok=int(row.get("ok") if row.get("ok") is not None else 1),
                    )
                )
                s.commit()
        except Exception:  # noqa: BLE001 - 记账失败绝不能影响业务
            pass
        # 同步累加窗口内新增字符：预算检查的缓存吸收这些增量前，也要把本次
        # 调用算进去，否则「30 秒缓存」会让接近上限的账号超发一个窗口。
        # 仅当 char_budget 开启时才累加：cap<=0 时 _budget_usage 会提前返回 None、
        # 永不读取/清空增量，累加只会留下一个持续增长、永不使用的整数。
        if uid and int(getattr(cfg.quota, "char_budget", 0) or 0) > 0:
            with _budget_lock:
                _budget_incr[uid] = _budget_incr.get(uid, 0) + prompt_chars + reply_chars

    bind_usage_recorder(_record_llm_usage)

    # ---------------------------------------------------------------- 累计字符预算
    # 次数额度挡不住「一次调用灌超长文本」：这里按账号统计**累计**已消耗的字符数
    # （输入+输出），超过 cfg.quota.char_budget 就拒绝新的模型调用。
    # 体验额度不按天重置，这份预算同理：用完就是体验结束。
    # 结果缓存 30 秒：后台 book 管道一次会串很多调用，不能每次都扫一遍账本。
    _budget_cache: dict[str, tuple[float, int]] = {}
    _budget_incr: dict[str, int] = {}  # 窗口内新增字符（尚未被缓存吸收），防 30 秒窗口超发
    _budget_reserved: dict[str, int] = {}  # 调用前并发预留的字符量（检查-记账窗口内防超发）
    _budget_lock = threading.Lock()

    def _budget_usage(uid: str) -> tuple[int, int] | None:
        """返回 (已用字符, 上限)；cap<=0 或未登录时 None。结果缓存 30 秒。"""
        cap = int(getattr(cfg.quota, "char_budget", 0) or 0)
        if cap <= 0 or not uid:
            return None
        now = time.time()
        with _budget_lock:
            hit = _budget_cache.get(uid)
            incr = _budget_incr.get(uid, 0)
        if hit and now - hit[0] < 30:
            return hit[1] + incr, cap
        with new_session() as s:
            used = int(
                s.scalar(
                    select(
                        func.coalesce(
                            func.sum(LLMUsage.prompt_chars + LLMUsage.reply_chars), 0
                        )
                    ).where(LLMUsage.user_id == uid)
                )
                or 0
            )
        with _budget_lock:
            _budget_cache[uid] = (now, used)
            _budget_incr[uid] = 0  # 回源后的基线已包含全部增量，清空窗口增量
        return used, cap

    def _budget_exhausted(uid: str) -> bool:
        """账号累计字符预算是否已用完；仅显式 quota_exempt 的账号永远 False。

        `is_admin` 不再自动免额度：管理员与普通账号一样受 char_budget 约束。
        「已用」= 已记账字符（含窗口增量）+ 并发调用前已预留的字符。加预留量后，
        多路并发在「检查通过但尚未记账」的窗口里就不会一起越过上限。
        """
        hit = _budget_usage(uid)
        if hit is None:
            return False
        used, cap = hit
        with _budget_lock:
            reserved = _budget_reserved.get(uid, 0)
        if used + reserved < cap:
            return False
        with new_session() as s:
            u = s.get(User, uid)
            return not (u is None or u.quota_exempt)

    def _reserve_budget(uid: str, amount: int) -> None:
        """调用前原子预留 amount 字符（由 llm 客户端按 prompt 大小调用）。"""
        if not uid or amount <= 0:
            return
        with _budget_lock:
            _budget_reserved[uid] = _budget_reserved.get(uid, 0) + amount

    def _release_budget(uid: str, amount: int) -> None:
        """调用结束释放预留（与 _reserve_budget 成对，幂等地扣回）。"""
        if not uid or amount <= 0:
            return
        with _budget_lock:
            cur = _budget_reserved.get(uid, 0) - amount
            if cur <= 0:
                _budget_reserved.pop(uid, None)
            else:
                _budget_reserved[uid] = cur

    def _llm_budget_check(uid: str) -> str | None:
        if not uid or not _budget_exhausted(uid):
            return None
        cap = int(getattr(cfg.quota, "char_budget", 0) or 0)
        return (
            f"体验模型用量已达上限（累计 {cap:,} 字符）；"
            "想要完整功能请自行部署（本项目已开源）。"
        )

    bind_usage_checker(_llm_budget_check)
    bind_budget_reserver(_reserve_budget, _release_budget)

    # 超大请求体由 Flask 先于接口检查拦下；给 /api 返回与接口一致的中文 JSON，
    # 不要让前端拿到 413 的 HTML 页面（F03-5）。
    # 模型调用失败（含累计字符预算耗尽）统一给 JSON，不让前端拿到 500 HTML。
    @app.errorhandler(LLMError)
    def _llm_error(exc):
        if request.path.startswith("/api/"):
            if isinstance(exc, RateLimitError):
                # 网关限流：前端据此弹窗提示「稍后再试 / 可自行部署」。
                return (
                    jsonify(
                        {"ok": False, "error": str(exc), "rate_limited": True}
                    ),
                    429,
                )
            if isinstance(exc, BudgetExceeded):
                return (
                    jsonify({"ok": False, "error": str(exc), "budget_exceeded": True}),
                    429,
                )
            return jsonify({"ok": False, "error": str(exc)}), 502
        return jsonify({"ok": False, "error": str(exc)}), 502

    @app.errorhandler(Exception)
    def _unhandled(exc):
        """兜底：/api 永远回 JSON，并把堆栈写进 data/error.log。

        之前 500 只留在 journalctl 里（有时连它都没有），/api/terms 报一次
        500 就再也查不到原因。这里把 traceback 落盘，排查有据可查。
        """
        from werkzeug.exceptions import HTTPException

        if isinstance(exc, HTTPException):
            return exc
        try:
            import traceback

            log = cfg.data_dir / "error.log"
            # 大小上限 + 简单轮转：不设限的话，攻击者反复触发 500 就能把 error.log
            # 追加到填满磁盘（磁盘耗尽 DoS）。超过 5MB 就改名成 .1，磁盘占用封顶约 10MB。
            try:
                if log.exists() and log.stat().st_size > 5 * 1024 * 1024:
                    log.replace(log.with_suffix(log.suffix + ".1"))
            except OSError:  # noqa: BLE001
                pass
            # 日志注入防护：request.path 用户可控（可能含 %0A 被 WSGI 解码成换行），
            # 去掉 CR/LF 避免伪造日志行、混淆审计。
            path_s = request.path.replace("\r", " ").replace("\n", " ")
            with log.open("a", encoding="utf-8") as fh:
                fh.write(f"\n===== {time.strftime('%Y-%m-%d %H:%M:%S')} {request.method} {path_s}\n")
                fh.write(traceback.format_exc())
        except Exception:  # noqa: BLE001 - 日志写不进去也不能盖掉响应
            pass
        if request.path.startswith("/api/"):
            return jsonify({"ok": False, "error": "服务器内部错误，请稍后重试"}), 500
        return "服务器内部错误", 500

    @app.errorhandler(RequestEntityTooLarge)
    def _upload_too_large(_exc):
        if request.path.startswith("/api/"):
            return jsonify({"ok": False, "error": "文件超过 20MB，先拆成几份再传"}), 400
        return jsonify({"ok": False, "error": "请求体过大"}), 413

    # ---------------------------------------------------------------- JSON 请求体形状
    # 所有端点都用 `request.get_json(silent=True) or {}` 再 `data.get(...)`。当请求体是
    # 合法 JSON 但为数组/字符串（如 `[1]`、`"x"`）时，get_json 返回 truthy 的非 dict，
    # `data.get` 直接 AttributeError → 500 → 落 error.log。在进入端点前统一拒绝非对象
    # JSON 体，既避免 500，也避免被用来反复触发 500 写日志。
    @app.before_request
    def _reject_non_dict_json():
        if request.method in ("GET", "HEAD", "OPTIONS"):
            return None
        if not (request.mimetype or "").startswith("application/json"):
            return None
        data = request.get_json(silent=True)
        if data is not None and not isinstance(data, dict):
            return jsonify({"ok": False, "error": "请求体必须是 JSON 对象"}), 400
        return None

    # ---------------------------------------------------------------- 当前账号
    # 把登录账号解析出来放进 g.uid：不仅 /api 要用，页面渲染主题下拉时也要按归属过滤，
    # 所以对所有请求（含页面与静态资源）都解析一次。
    @app.before_request
    def _set_current_user():
        g.uid = verify_token(extract_token()) or ""
        path = request.path
        kind = path[5:].strip("/") if path.startswith("/api/") else "page"
        set_usage_context(user_id=g.uid, kind=kind or "api", profile="")

    # ---------------------------------------------------------------- 用户自带 LLM
    # 【设置】里填的 base_url / model / api_key 由浏览器每次请求放在 X-Ilearn-LLM
    # 里带过来（base64url(JSON)，避免中文/特殊字符破坏 header）。解析结果只放 g：
    # 请求结束即随请求上下文一起销毁，不写 DB、不写 config.json、不写事件/日志，
    # 也绝不碰全局 cfg.llm —— 否则一个用户填 key 会影响到所有账号。
    @app.before_request
    def _user_llm_override():
        if not g.get("uid"):
            return None
        raw = request.headers.get("X-Ilearn-LLM", "")
        if not raw or len(raw) > 4096:
            return None
        try:
            padded = raw + "=" * (-len(raw) % 4)
            data = json.loads(base64.urlsafe_b64decode(padded).decode("utf-8"))
            if not isinstance(data, dict):
                return None
            base_url = str(data.get("base_url") or "").strip().rstrip("/")
            api_key = str(data.get("api_key") or "").strip()
            model = str(data.get("model") or "").strip()[:200]
            parsed = urlparse(base_url)
            if (
                parsed.scheme not in ("http", "https")
                or not parsed.netloc
                or not api_key
                or len(base_url) > 500
                or len(api_key) > 1000
                # 请求头解析阶段**只做 scheme / 字面 IP 校验，不解析 DNS**：
                # 每个请求（无论是否真的会调用模型）都在 before_request 里同步
                # socket.getaddrinfo，等于把「任意已登录用户发一个假 base_url」变成
                # 阻塞式 DNS 外带 + 线程耗尽入口。真正的公网判定推迟到 client 实际
                # 发起请求时（client._request 里仍会完整校验并解析 DNS）。
                or not is_public_base_url(base_url, resolve_dns=False)
            ):
                return None
        except Exception:  # noqa: BLE001 - 请求头完全由客户端控制，坏了就当没带
            return None
        g.llm_override = {"base_url": base_url, "model": model, "api_key": api_key}
        return None

    # ---------------------------------------------------------------- 鉴权拦截
    # 未登录可以看页面，但调不动后台 API —— 与 ARTEX 的 requireAuth 同一思路：
    # 只拦 /api（页面与静态资源天然放行）；/api/auth/* 与 /api/health 必须豁免，
    # 否则「没登录就连登录接口都调不通」，等于把自己锁在门外。
    @app.before_request
    def _require_api_auth():
        path = request.path
        if not path.startswith("/api/"):
            return None
        if path.startswith(AUTH_PREFIX) or path in AUTH_EXEMPT:
            return None
        if g.get("uid"):
            return None
        return jsonify({"ok": False, "error": "未登录，请先登录", "need_auth": True}), 401

    # ---------------------------------------------------------------- 账号额度熔断
    # 每个账号分到的体验额度是固定的（quota.char_budget，管理员/免额度账号除外）。
    # 额度用完只停「会烧模型 / 会写库」的动作，不冻结账号：
    # 用户已经产生的对话、报告、术语图谱、题库、练习记录都是他们自己的数据，
    # 必须还能查看、复制、导出 —— 否则额度一满，辛苦问答的内容就全看不到了。
    # 只读请求（GET/HEAD/OPTIONS）一律放行；真正调模型时客户端还有 BudgetExceeded
    # 兜底，不会因为放行 GET 就偷偷消耗 api key。
    @app.before_request
    def _require_account_quota():
        path = request.path
        if not path.startswith("/api/") or path.startswith(AUTH_PREFIX) or path in AUTH_EXEMPT:
            return None
        if request.method in ("GET", "HEAD", "OPTIONS"):
            return None
        uid = g.get("uid", "")
        if not uid or not _budget_exhausted(uid):
            return None
        return (
            jsonify(
                {
                    "ok": False,
                    "error": (
                        "本账号的体验额度已用完，当前为只读模式："
                        "已有对话、报告、图谱和练习记录仍可查看、复制和导出；"
                        "如需继续生成内容请自行部署（本项目已开源）。"
                    ),
                    "account_exhausted": True,
                    "quota_exhausted": True,
                    "read_only": True,
                }
            ),
            403,
        )

    # ---------------------------------------------------------------- CSRF
    # 凭证只在 cookie 里，跨站请求会自动带上。非安全方法校验 Origin / Sec-Fetch-Site，
    # 并且一律要求 X-Ilearn-Requested: 1（跨站简单请求带不上自定义头）。
    # 会写库的 GET 端点同样要求这个头，避免 <img>/<script> 触发落库并烧 token。
    CSRF_HEADER = "X-Ilearn-Requested"
    CSRF_GET_PATHS = frozenset({"/api/practice/next"})

    @app.before_request
    def _csrf_guard():
        path = request.path
        if not path.startswith("/api/"):
            return None
        unsafe = request.method not in ("GET", "HEAD", "OPTIONS")
        if not unsafe and path not in CSRF_GET_PATHS:
            return None
        origin = request.headers.get("Origin") or ""
        if origin and urlparse(origin).netloc != request.host:
            return jsonify({"ok": False, "error": "跨站请求被拒绝"}), 403
        if request.headers.get("Sec-Fetch-Site") == "cross-site":
            return jsonify({"ok": False, "error": "跨站请求被拒绝"}), 403
        # 写请求与写库型 GET 都必须带自定义头；只对 GET 白名单之外的只读请求放行
        if request.headers.get(CSRF_HEADER) != "1":
            return jsonify({"ok": False, "error": "缺少同源请求头"}), 403
        return None

    # ---------------------------------------------------------------- 越权防护
    # 主题是隔离锚点：资料 / 概念 / 题目 / 报告 / 复习项都通过 topic_id 挂到主题。
    # 参数可能来自 query / 路径 / JSON body（含嵌套数组）/ multipart form —— 少读一处
    # 就是一条越权入口（历史上 multipart 上传正是从 form 漏过去的）。
    RESOURCE_MODELS = {
        "topic": Topic,
        "source": Source,
        "concept": Concept,
        "artifact": Artifact,
        "question": Question,
        "review": ReviewItem,
    }
    RESOURCE_KEYS = {
        "topic_id": "topic", "topic": "topic", "tid": "topic", "topicId": "topic",
        "source_id": "source", "sourceId": "source",
        "concept_id": "concept", "conceptId": "concept",
        "artifact_id": "artifact", "artifactId": "artifact",
        "question_id": "question", "questionId": "question", "qid": "question",
        "review_item_id": "review", "review_id": "review", "reviewItemId": "review",
    }

    def _referenced_resources():
        found: list[tuple[str, str]] = []

        def scan(obj, depth=0):
            if isinstance(obj, dict):
                for k, v in obj.items():
                    kind = RESOURCE_KEYS.get(k)
                    if kind and isinstance(v, (str, int)) and str(v).strip():
                        found.append((kind, str(v).strip()))
                    elif depth < 3 and isinstance(v, (dict, list)):
                        scan(v, depth + 1)
            elif isinstance(obj, list) and depth < 3:
                for v in obj:
                    scan(v, depth + 1)

        for mapping in (request.args, request.view_args or {}):
            scan({k: mapping.get(k) for k in mapping.keys()})
        # multipart / urlencoded：get_json() 读不到，必须单独扫 form
        if request.mimetype in ("multipart/form-data", "application/x-www-form-urlencoded"):
            scan({k: request.form.get(k) for k in request.form.keys()})
        body = request.get_json(silent=True)
        if isinstance(body, dict):
            scan(body)
        return list(dict.fromkeys(found))

    @app.before_request
    def _guard_resource_owner():
        path = request.path
        if (
            not path.startswith("/api/")
            or path.startswith(AUTH_PREFIX)
            or path in AUTH_EXEMPT
        ):
            return None
        uid = g.get("uid", "")
        if not uid:
            return None  # 没登录的情况交给上面的鉴权拦截处理
        refs = _referenced_resources()
        if not refs:
            return None

        with deps.db() as s:
            owners: dict[str, str] = {}
            for kind, rid in refs:
                row = s.get(RESOURCE_MODELS[kind], rid)
                if row is None:
                    # 主题沿用原来的「不存在即 403」；其它资源交给端点报 404
                    if kind == "topic":
                        return jsonify({"ok": False, "error": "无权访问该主题"}), 403
                    continue
                if kind in ("topic", "review"):
                    owner = str(getattr(row, "user_id", "") or "")
                else:
                    tid = str(getattr(row, "topic_id", "") or "")
                    if not tid:
                        continue  # 无主题锚点的历史数据由端点自身过滤
                    if tid not in owners:
                        t = s.get(Topic, tid)
                        owners[tid] = str(t.user_id or "") if t else ""
                    owner = owners[tid]
                if owner != uid:
                    # 只读请求伪装成「不存在」，不泄露他人资源是否存在；
                    # 写请求给明确提示，前端才知道是权限问题而不是数据丢了。
                    if request.method in ("GET", "HEAD", "OPTIONS"):
                        return jsonify({"ok": False, "error": "资源不存在"}), 404
                    msg = "无权访问该主题" if kind == "topic" else "无权访问该资源"
                    return jsonify({"ok": False, "error": msg}), 403
        return None

    # ---------------------------------------------------------------- 安全响应头
    # 纵深防御：nosniff 防 MIME 嗅探、DENY 防点击劫持、Referrer-Policy 收敛来源。
    # CSP 只加「不会破坏现有内联脚本/样式」的子集（frame-ancestors / object-src /
    # base-uri），其余交给 X-Frame-Options，避免误伤前端手写的内联 DOM。
    @app.after_request
    def _security_headers(resp):
        resp.headers.setdefault("X-Content-Type-Options", "nosniff")
        resp.headers.setdefault("X-Frame-Options", "DENY")
        resp.headers.setdefault("Referrer-Policy", "same-origin")
        resp.headers.setdefault(
            "Content-Security-Policy",
            "frame-ancestors 'none'; object-src 'none'; base-uri 'self'",
        )
        return resp

    if start_engine and (not cfg.debug or os.environ.get("WERKZEUG_RUN_MAIN") == "true"):
        runtime.start()

    return app


def get_ilearn(app: Flask) -> dict:
    return app.extensions["ilearn"]  # type: ignore[no-any-return]
