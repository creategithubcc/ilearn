"""鉴权与账号管理接口。

挂在 /api/auth/ 前缀下 —— 拦截器对这个前缀整体放行，否则「没登录就连登录接口都调不了」。
demo 形态下开放自助注册（/auth/register，受每日上限与来源限流约束）；管理员仍可在后台建号，
并可用 quota_exempt 标记特定账号免额度。
"""

from __future__ import annotations

import datetime
import hmac
import ipaddress
import os
import threading
import time
from typing import Any

from flask import jsonify, request
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from werkzeug.wrappers.response import Response

from ...db.base import new_id
from ...db.base import utcnow as _utcnow
from ...db.models import LLMUsage, Setting, User
from .. import deps, quota
from . import api_bp
from ..auth import (
    TOKEN_COOKIE,
    TOKEN_TTL_SECONDS,
    extract_token,
    hash_password,
    issue_token,
    validate_password,
    validate_username,
    verify_password,
    verify_token,
)

MAX_FAILS = 8      # 同一来源连续失败上限
FAIL_WINDOW = 300  # 统计窗口（秒）
# 来源标识来自客户端可伪造的 X-Forwarded-For 末段：不封顶的话，
# 每次换一个假 IP 就多一个 dict 键，等于给了个低成本的内存耗尽入口。
FAILS_MAX_SOURCES = 5000
_fails: dict[str, list[float]] = {}

# 账号不存在时也跑一次 bcrypt（拿固定哈希垫一下），让响应时间不泄露"账号是否存在"
_DUMMY_HASH = hash_password("ilearn-nonexistent-placeholder")


def _trusts_proxy() -> bool:
    """是否信任 X-Forwarded-For。仅在显式声明「部署于可信反向代理之后」时成立。

    直接暴露（无前置代理、或代理未覆写 XFF）时，客户端可以伪造 XFF 头轮换来源，
    从而绕过登录失败锁定（MAX_FAILS）与单来源注册限流（MAX_REG_PER_SOURCE）。
    因此默认**不信任** XFF，只认真实连接地址 remote_addr；只有运维显式设
    ILEARN_TRUST_PROXY=1（且代理确实用 $proxy_add_x_forwarded_for 覆写/追加）
    时才取 XFF 末段。
    """
    return os.environ.get("ILEARN_TRUST_PROXY", "").strip().lower() in ("1", "true", "yes")


def _source() -> str:
    """限流用的来源标识。

    默认返回 remote_addr（客户端无法伪造）。仅在 ILEARN_TRUST_PROXY=1 时，
    才取 X-Forwarded-For 的**最后一段**（nginx 的 $proxy_add_x_forwarded_for
    会把真实连接地址追加在末尾）。
    """
    if _trusts_proxy():
        xff = request.headers.get("X-Forwarded-For", "") or ""
        parts = [p.strip() for p in xff.split(",") if p.strip()]
        if parts:
            return parts[-1][:64]
    return (request.remote_addr or "")[:64]


def _cookie_secure() -> bool:
    """会话 Cookie 是否加 Secure。

    - ILEARN_COOKIE_SECURE=1/0 → 显式强制开 / 关。
    - 直连 TLS（request.is_secure）→ Secure。
    - 反向代理终止 TLS 且 ILEARN_TRUST_PROXY=1 → 信任 X-Forwarded-Proto: https。

    之前仅凭 request.is_secure 判断：反代终止 TLS 时后端看到的 is_secure 恒为
    False，7 天有效的会话 Cookie 会不带 Secure，可被明文 HTTP 链路窃取。现在
    只要运维声明「在可信反代之后」并传了 X-Forwarded-Proto，就按 https 处理。
    本地纯 HTTP 开发（无代理、无显式设置）保持非 Secure，否则登录态会失效。
    """
    v = os.environ.get("ILEARN_COOKIE_SECURE", "").strip().lower()
    if v in ("1", "true", "yes"):
        return True
    if v in ("0", "false", "no"):
        return False
    if request.is_secure:
        return True
    if _trusts_proxy():
        proto = (request.headers.get("X-Forwarded-Proto", "") or "").split(",")[0].strip().lower()
        return proto == "https"
    return False


def _is_throttled(src: str) -> bool:
    now = time.time()
    arr = [t for t in _fails.get(src, []) if now - t < FAIL_WINDOW]
    # 只为「确有失败记录」的来源保留条目：以前这里无条件写回，
    # 任何伪造的 X-Forwarded-For 调一次注册/登录就能在内存里留一个空列表。
    if arr:
        _fails[src] = arr
    else:
        _fails.pop(src, None)
    return len(arr) >= MAX_FAILS


def _add_fail(src: str) -> None:
    _fails.setdefault(src, []).append(time.time())
    if len(_fails) > FAILS_MAX_SOURCES:
        now = time.time()
        # 先清已经出了窗口的旧来源；若仍在攻击窗口里，再按插入顺序丢掉最旧的，
        # 宁可少限流一部分伪造来源，也不让进程内存被无限撑大。
        for k in [k for k, v in _fails.items() if not v or now - v[-1] > FAIL_WINDOW]:
            _fails.pop(k, None)
        while len(_fails) > FAILS_MAX_SOURCES:
            _fails.pop(next(iter(_fails)), None)


def _clear_fail(src: str) -> None:
    _fails.pop(src, None)


# 按「用户名」的失败计数：来源限流挡不住「换 IP 猜同一个账号」的分布式口令
# 猜测（多进程部署时 _fails 还只是进程内计数）。与 _fails 结构一致，键为小写用户名。
MAX_USER_FAILS = 8
_user_fails: dict[str, list[float]] = {}
USER_FAILS_MAX = 5000


def _user_is_throttled(name: str) -> bool:
    now = time.time()
    arr = [t for t in _user_fails.get(name, []) if now - t < FAIL_WINDOW]
    if arr:
        _user_fails[name] = arr
    else:
        _user_fails.pop(name, None)
    return len(arr) >= MAX_USER_FAILS


def _add_user_fail(name: str) -> None:
    _user_fails.setdefault(name, []).append(time.time())
    if len(_user_fails) > USER_FAILS_MAX:
        now = time.time()
        for k in [k for k, v in _user_fails.items() if not v or now - v[-1] > FAIL_WINDOW]:
            _user_fails.pop(k, None)
        while len(_user_fails) > USER_FAILS_MAX:
            _user_fails.pop(next(iter(_user_fails)), None)


def _clear_user_fail(name: str) -> None:
    _user_fails.pop(name, None)


# 同一来源每天最多注册几个号：全局 200/天的上限挡不住一个 IP 刷满，
# 也不该让一个共享出口（公司 NAT）无限开号。内存计数，重启归零可接受。
MAX_REG_PER_SOURCE = 5
_reg_day = ""
_reg_counts: dict[str, int] = {}
# 「检查 + 累加」必须是一次原子操作：以前分成两步，并发注册都能先通过
# _reg_allowed 的检查，再各自 _reg_record，单来源上限形同虚设。
_reg_lock = threading.Lock()


def _reg_try_reserve(src: str) -> bool:
    """在同一把锁里完成「今天还可不可以注册」检查并占一个名额。"""
    global _reg_day
    today = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d")
    with _reg_lock:
        if today != _reg_day:
            _reg_day = today
            _reg_counts.clear()
        used = _reg_counts.get(src, 0)
        if used >= MAX_REG_PER_SOURCE:
            return False
        _reg_counts[src] = used + 1
        return True


def _reg_release(src: str) -> None:
    """注册因输入错误 / 重名 / 落库失败而没成功时，把占用的名额还回去。"""
    with _reg_lock:
        used = _reg_counts.get(src, 0)
        if used > 0:
            _reg_counts[src] = used - 1


def _is_loopback(src: str) -> bool:
    try:
        return ipaddress.ip_address(src).is_loopback
    except ValueError:
        return False


def _with_cookie(payload: dict[str, Any], token: str) -> Response:
    """统一写 HttpOnly cookie：同源 fetch 自动带上，JS 读不到（XSS 时不会被偷）；
    同时把 token 放进响应体，方便脚本调用走 Authorization 头。"""
    resp = jsonify({**payload, "token": token})
    resp.set_cookie(
        TOKEN_COOKIE,
        token,
        max_age=TOKEN_TTL_SECONDS,
        httponly=True,
        samesite="Lax",
        secure=_cookie_secure(),
        path="/",
    )
    return resp


def _current_user(s) -> User | None:
    uid = verify_token(extract_token())
    if not uid:
        return None
    return s.get(User, uid)


def _save_failed(exc: Exception) -> tuple[Response, int]:
    """兜底 500：异常细节只进服务端日志，不回给客户端。

    之前把 {exc} 直接拼进响应体，等于把驱动错误、SQL 片段、
    数据库路径一并交给任何调用者。
    """
    try:
        from flask import current_app

        current_app.logger.exception("账号接口保存失败")
    except Exception:  # noqa: BLE001
        pass
    return jsonify({"ok": False, "error": "保存失败，请稍后重试"}), 500


def _admin_or_error(s) -> tuple[User | None, tuple[Response, int] | None]:
    """管理员身份校验；返回 (管理员对象, None) 或 (None, 错误响应)。"""
    me = _current_user(s)
    if me is None:
        return None, (jsonify({"ok": False, "error": "未授权"}), 401)
    if not me.is_admin:
        return None, (jsonify({"ok": False, "error": "只有管理员可以管理账号"}), 403)
    return me, None


# ---------------------------------------------------------------- 登录相关


@api_bp.get("/auth/status")
def auth_status():
    """是否已有账号 + 注册通道状态。前端据此显示「初始化管理员」还是「登录/注册」。"""
    try:
        with deps.db() as s:
            count = s.scalar(select(func.count()).select_from(User)) or 0
            cfg = deps.cfg()
            limit = cfg.quota.daily_register_limit
            if limit > 0:
                now = _utcnow()
                since = datetime.datetime(now.year, now.month, now.day, 0, 0, 0)
                used_today = quota.daily_registrations(s, since)
                remaining = max(0, limit - used_today)
            else:
                remaining = 0
    except Exception:
        # 库读不出来绝不能当成「还没初始化」—— 那等于把用户推向覆盖已有账号的路
        return jsonify({"ok": False, "error": "数据源暂时不可用，请稍后重试"}), 503
    return jsonify({
        "ok": True,
        "initialized": count > 0,
        "registration_open": limit > 0,
        "register_remaining": remaining,
        "daily_register_limit": limit,
    })


@api_bp.post("/auth/init")
def auth_init():
    """首次初始化：创建第一个账号，自动成为管理员。已有账号则拒绝。

    这个接口没有登录态可校验（它就是为了创建第一个账号），若公开暴露，部署后
    到管理员创建之间的窗口期里任何人先到先得。因此默认只允许本机调用；部署在
    公网 / 反代之后时，设置 ILEARN_INIT_TOKEN=<随机串>，并在初始化请求里带上
    同样的 init_token。
    """
    data = request.get_json(silent=True) or {}
    expected = os.environ.get("ILEARN_INIT_TOKEN", "").strip()
    if expected:
        given = str(data.get("init_token") or "")
        if not hmac.compare_digest(given, expected):
            return jsonify({"ok": False, "error": "初始化令牌不正确"}), 403
    elif not _is_loopback(_source()):
        return (
            jsonify(
                {
                    "ok": False,
                    "error": "首个管理员只能在本机初始化；远程部署请设置 ILEARN_INIT_TOKEN 后重试",
                }
            ),
            403,
        )

    username = (data.get("username") or "").strip()
    password = data.get("password") or ""

    msg = validate_username(username) or validate_password(password)
    if msg:
        return jsonify({"ok": False, "error": msg}), 400

    try:
        with deps.db() as s:
            count = s.scalar(select(func.count()).select_from(User)) or 0
            if count > 0:
                return jsonify({"ok": False, "error": "已有账号，请直接登录"}), 403
            user = User(
                id=new_id("usr"),
                username=username,
                password_hash=hash_password(password),
                is_admin=1,  # 第一个账号自动成为管理员
            )
            s.add(user)
            s.flush()
            uid = user.id
            # 「仅首次可设」的并发安全落在 setting.key 主键约束上：两个并发
            # /auth/init 都读得到 count=0，但第二个插入这行会撞主键、整笔事务
            # 回滚（含刚建的管理员），从而保证全库只有一个首个管理员。
            s.add(Setting(key="auth.initialized", value=uid))
    except IntegrityError:
        # 用户名撞唯一约束，或 auth.initialized 撞主键（并发首初始化）都会到这里；
        # 后者说明已有账号，按「已有账号」处理。
        return jsonify({"ok": False, "error": "账号已存在"}), 409
    except Exception as exc:
        return _save_failed(exc)

    return _with_cookie({"ok": True, "username": username, "is_admin": True}, issue_token(uid))


@api_bp.post("/auth/login")
def auth_login():
    src = _source()
    data = request.get_json(silent=True) or {}
    username = (data.get("username") or "").strip()
    password = data.get("password") or ""
    uname_lower = username.lower()
    # 按账号限流：换 IP 也猜不动同一个用户名（来源限流挡不住分布式口令猜测）
    if uname_lower and _user_is_throttled(uname_lower):
        return jsonify(
            {"ok": False, "error": f"该账号尝试失败次数过多，请 {FAIL_WINDOW // 60} 分钟后再试"}
        ), 429

    try:
        with deps.db() as s:
            found = s.scalar(select(User).where(User.username == username))
            uid = found.id if found else ""
            uname = found.username if found else ""
            is_admin = bool(found.is_admin) if found else False
            stored_hash = found.password_hash if found else ""
            # 被停用的账号按「账号不存在」处理：不泄露状态，也给不出可用凭证
            if found is not None and int(getattr(found, "disabled", 0) or 0):
                found = None
                uid = uname = stored_hash = ""
                is_admin = False
            token_version = int(getattr(found, "token_version", 0) or 0) if found else 0
    except Exception:
        return jsonify({"ok": False, "error": "数据源暂时不可用，请稍后重试"}), 503

    # 账号不对也照样跑一次 bcrypt 校验：不让响应时间泄露"账号是否存在"
    name_ok = bool(found)
    pwd_ok = verify_password(password, stored_hash or _DUMMY_HASH)
    if not (name_ok and pwd_ok):
        _add_fail(src)
        _add_user_fail(uname_lower)
        # 达到上限的这一次就回 429（来源 或 用户名 任一维度触发）
        if _is_throttled(src) or _user_is_throttled(uname_lower):
            return jsonify(
                {"ok": False, "error": f"尝试失败次数过多，请 {FAIL_WINDOW // 60} 分钟后再试"}
            ), 429
        return jsonify({"ok": False, "error": "用户名或密码错误"}), 401

    # 凭证正确必须无条件放行并清空计数：如果限流判断放在密码校验之前，
    # 一旦触发限流就连正确密码都登不进来，_clear_fail 永远执行不到，
    # 只能干等窗口过期或重启进程（L-09 step5 要求「登录成功后注册恢复」）。
    _clear_fail(src)
    _clear_user_fail(uname_lower)
    return _with_cookie(
        {"ok": True, "username": uname, "is_admin": is_admin},
        issue_token(uid, token_version),
    )


@api_bp.post("/auth/register")
def auth_register():
    """开放自助注册（demo 用）。每日上限 + 来源限流防爆破；注册成功直接登录。"""
    src = _source()
    if _is_throttled(src):
        return jsonify(
            {"ok": False, "error": f"尝试失败次数过多，请 {FAIL_WINDOW // 60} 分钟后再试"}
        ), 429

    data = request.get_json(silent=True) or {}
    # 注册前必须明确确认风险告知（前端弹窗点击后才置为 true）
    if not data.get("risk_ack"):
        return jsonify({"ok": False, "error": "请先阅读并确认注册风险提示"}), 400
    username = (data.get("username") or "").strip()
    password = data.get("password") or ""

    msg = validate_username(username) or validate_password(password)
    if msg:
        # 无效输入同样计入来源失败配额：否则脚本可以用不合法参数无限刷接口
        _add_fail(src)
        return jsonify({"ok": False, "error": msg}), 400

    cfg = deps.cfg()
    limit = cfg.quota.daily_register_limit
    if limit <= 0:
        return jsonify({"ok": False, "error": "注册通道已关闭"}), 403

    # 先原子占名额，失败再退还——检查和累加之间不再有并发窗口
    if not _reg_try_reserve(src):
        return jsonify(
            {"ok": False, "error": "这个网络今天注册的账号已达上限，明天再来或联系管理员"}
        ), 429

    try:
        with deps.db() as s:
            # 每日注册上限：统计今日 0 点（UTC）以来的注册数
            now = _utcnow()
            since = datetime.datetime(now.year, now.month, now.day, 0, 0, 0)
            used_today = quota.daily_registrations(s, since)
            if used_today >= limit:
                _reg_release(src)
                return jsonify({
                    "ok": False,
                    "error": f"今日注册名额已满（{limit}/天），明天再来或联系管理员。",
                    "register_remaining": 0,
                }), 429

            dup = s.scalar(
                select(func.count()).select_from(User).where(User.username == username)
            ) or 0
            if dup:
                _reg_release(src)
                _add_fail(src)
                _add_user_fail(username.lower())  # 减缓按用户名枚举存在性
                return jsonify({"ok": False, "error": "账号已存在"}), 409

            user = User(
                id=new_id("usr"),
                username=username,
                password_hash=hash_password(password),
                is_admin=0,
                quota_exempt=0,
            )
            s.add(user)
            s.flush()
            uid = user.id
    except IntegrityError:
        _reg_release(src)
        _add_fail(src)
        _add_user_fail(username.lower())  # 并发撞唯一约束：同样减缓枚举
        return jsonify({"ok": False, "error": "账号已存在"}), 409
    except Exception as exc:
        _reg_release(src)
        _add_fail(src)
        return _save_failed(exc)

    return _with_cookie(
        {"ok": True, "username": username, "is_admin": False}, issue_token(uid)
    )


@api_bp.post("/auth/logout")
def auth_logout():
    # 登出不只删 Cookie，还要作废服务端凭证：token_version +1 让所有已签发的旧
    # token（含泄露到别处的副本）立即失效，而不是还能用到 7 天过期。
    try:
        with deps.db() as s:
            me = _current_user(s)
            if me is not None:
                me.token_version = int(getattr(me, "token_version", 0) or 0) + 1
                s.commit()
    except Exception:  # noqa: BLE001 - 版本递增失败也不阻断登出
        pass
    resp = jsonify({"ok": True})
    resp.delete_cookie(
        TOKEN_COOKIE,
        path="/",
        samesite="Lax",
        secure=_cookie_secure(),
    )
    return resp


@api_bp.get("/auth/me")
def auth_me():
    """当前登录态。用来决定顶栏按钮显示「登录」还是「退出」，并回传账号名与
    累计模型字符预算，让用户一眼看清「我是谁」「还剩多少额度」。"""
    try:
        with deps.db() as s:
            me = _current_user(s)
            if me is None:
                return jsonify({"ok": True, "authenticated": False, "username": "", "is_admin": False})
            # 仅显式 quota_exempt 不受预算约束；管理员同样计入 char_budget
            exempt = bool(getattr(me, "quota_exempt", 0))
            char_budget = int(getattr(deps.cfg().quota, "char_budget", 0) or 0)
            char_used = 0
            # 免额度账号不受预算熔断约束；普通账号（含管理员）才算累计字符
            if not exempt and char_budget > 0:
                char_used = int(
                    s.scalar(
                        select(
                            func.coalesce(
                                func.sum(LLMUsage.prompt_chars + LLMUsage.reply_chars), 0
                            )
                        ).where(LLMUsage.user_id == me.id)
                    )
                    or 0
                )
            return jsonify({
                "ok": True,
                "authenticated": True,
                "username": me.username,
                "is_admin": bool(me.is_admin),
                "quota_exempt": exempt,
                "char_used": char_used,
                "char_budget": char_budget,
            })
    except Exception:
        return jsonify({"ok": False, "error": "数据源暂时不可用，请稍后重试"}), 503


@api_bp.post("/auth/change-password")
def auth_change_password():
    """改自己的密码：需要当前凭证 + 旧密码（此前缀被拦截器整体放行，凭证在这里校验）。"""
    try:
        with deps.db() as s:
            me = _current_user(s)
            if me is None:
                return jsonify({"ok": False, "error": "未授权"}), 401

            data = request.get_json(silent=True) or {}
            old = data.get("old_password") or ""
            new = data.get("new_password") or ""

            msg = validate_password(new)
            if msg:
                return jsonify({"ok": False, "error": msg}), 400
            if not verify_password(old, me.password_hash):
                return jsonify({"ok": False, "error": "当前密码错误"}), 401

            me.password_hash = hash_password(new)
            # 版本 +1：所有已签发的旧凭证（包括别处设备上的 cookie）立即失效，
            # 只给当前这台设备换发新凭证。之前 token 里没有版本，改密只是换了个
            # cookie，泄露出去的旧 token 仍能用到 7 天过期。
            me.token_version = int(getattr(me, "token_version", 0) or 0) + 1
            uid = me.id
            ver = me.token_version
    except Exception as exc:
        return _save_failed(exc)

    return _with_cookie({"ok": True}, issue_token(uid, ver))


# ---------------------------------------------------------------- 账号管理（仅管理员）


@api_bp.get("/users")
def list_users():
    try:
        with deps.db() as s:
            _, err = _admin_or_error(s)
            if err:
                return err
            rows = s.scalars(select(User).order_by(User.created_at.asc())).all()
            data = [
                {
                    "id": u.id,
                    "username": u.username,
                    "is_admin": bool(u.is_admin),
                    "quota_exempt": bool(u.quota_exempt),
                    "disabled": bool(getattr(u, "disabled", 0)),
                    "created_at": u.created_at.isoformat() if u.created_at else "",
                }
                for u in rows
            ]
    except Exception as exc:
        return _save_failed(exc)
    return jsonify({"ok": True, "users": data})


@api_bp.post("/users")
def create_user():
    """管理员建号。可传 quota_exempt 标记特定账号免额度（默认 False）。"""
    data = request.get_json(silent=True) or {}
    username = (data.get("username") or "").strip()
    password = data.get("password") or ""
    is_admin = bool(data.get("is_admin"))
    quota_exempt = bool(data.get("quota_exempt"))

    msg = validate_username(username) or validate_password(password)
    if msg:
        return jsonify({"ok": False, "error": msg}), 400

    try:
        with deps.db() as s:
            _, err = _admin_or_error(s)
            if err:
                return err
            dup = s.scalar(select(func.count()).select_from(User).where(User.username == username)) or 0
            if dup:
                return jsonify({"ok": False, "error": "账号已存在"}), 409
            user = User(
                id=new_id("usr"),
                username=username,
                password_hash=hash_password(password),
                is_admin=1 if is_admin else 0,
                quota_exempt=1 if quota_exempt else 0,
            )
            s.add(user)
            s.flush()
            uid = user.id
    except IntegrityError:
        return jsonify({"ok": False, "error": "账号已存在"}), 409
    except Exception as exc:
        return _save_failed(exc)

    return jsonify({
        "ok": True,
        "user_id": uid,
        "username": username,
        "is_admin": is_admin,
        "quota_exempt": quota_exempt,
    })


@api_bp.patch("/users/<user_id>")
def update_user(user_id: str):
    """管理员处置账号：停用 / 恢复、免额度开关、强制下线。

    停用或强制下线都会把 token_version +1，使该账号所有已签发的凭证立即失效；
    管理员不能停用自己，避免把自己锁在门外。
    """
    data = request.get_json(silent=True) or {}
    try:
        with deps.db() as s:
            me, err = _admin_or_error(s)
            if err:
                return err
            target = s.get(User, user_id)
            if target is None:
                return jsonify({"ok": False, "error": "账号不存在"}), 404
            if "disabled" in data:
                if target.id == me.id:
                    return jsonify({"ok": False, "error": "不能停用当前登录的管理员账号"}), 400
                target.disabled = 1 if data.get("disabled") else 0
                if target.disabled:
                    target.token_version = int(getattr(target, "token_version", 0) or 0) + 1
            if "quota_exempt" in data:
                target.quota_exempt = 1 if data.get("quota_exempt") else 0
            if data.get("force_logout"):
                target.token_version = int(getattr(target, "token_version", 0) or 0) + 1
            s.commit()
            out = {
                "user_id": target.id,
                "username": target.username,
                "disabled": bool(target.disabled),
                "quota_exempt": bool(target.quota_exempt),
                "token_version": int(target.token_version or 0),
            }
    except Exception as exc:  # noqa: BLE001
        return _save_failed(exc)
    return jsonify({"ok": True, **out})
