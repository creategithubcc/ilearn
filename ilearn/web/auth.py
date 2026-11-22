"""鉴权：密码哈希（bcrypt）与登录凭证（带过期的签名串）。

做法对齐 ARTEX-main/server/auth.go：
- 密码用 bcrypt 存哈希，永不明文；校验用恒定时间比较
- 凭证是带过期时间的签名串（Flask 自带的 itsdangerous，语义等价于 JWT HS256），
  7 天有效期。凭证里携带的是 **user_id** 而不是用户名 —— 账号改名不影响登录态，
  且做数据隔离时可以直接拿它当过滤条件
- 密码强度在服务端校验：只放前端等于没放，直接打 API 就能绕过
"""

from __future__ import annotations

import re
import time
from typing import Any

import bcrypt
from flask import current_app, request
from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer

# ---------------------------------------------------------------- 常量

TOKEN_COOKIE = "ilearn_token"
TOKEN_HEADER = "Authorization"
TOKEN_TTL_SECONDS = 7 * 24 * 3600  # 7 天，与 ARTEX 的 jwtTTL 一致

MIN_PASSWORD_LEN = 8
MAX_PASSWORD_BYTES = 72  # bcrypt 硬上限，超了 GenerateFromPassword 会直接报错

USERNAME_RE = re.compile(r"^[A-Za-z0-9_-]{3,32}$")


# ---------------------------------------------------------------- 密码


def hash_password(plain: str) -> str:
    """生成 bcrypt 哈希。内部已加随机盐，同样的密码两次结果不同，这是对的。"""
    return bcrypt.hashpw(plain.encode("utf-8"), bcrypt.gensalt()).decode("utf-8")


def verify_password(plain: str, hashed: str) -> bool:
    """恒定时间比较；哈希串损坏时按校验失败处理，绝不抛给调用方。"""
    try:
        return bcrypt.checkpw(plain.encode("utf-8"), hashed.encode("utf-8"))
    except (ValueError, TypeError):
        return False


def validate_password(plain: str) -> str:
    """返回空串表示通过；否则返回可直接展示给用户的中文原因。"""
    if len(plain) < MIN_PASSWORD_LEN:
        return f"密码至少 {MIN_PASSWORD_LEN} 位"
    if len(plain.encode("utf-8")) > MAX_PASSWORD_BYTES:
        return f"密码不能超过 {MAX_PASSWORD_BYTES} 字节（bcrypt 上限，约 24 个汉字）"
    return ""


def validate_username(name: str) -> str:
    """账号名合法性。限制字符集，避免显示歧义和检索上的麻烦。"""
    n = (name or "").strip()
    if not n:
        return "账号不能为空"
    if not USERNAME_RE.match(n):
        return "账号需 3-32 位，且只能包含字母、数字、下划线或短横线"
    return ""


# ---------------------------------------------------------------- 凭证


def _serializer() -> URLSafeTimedSerializer:
    return URLSafeTimedSerializer(current_app.config["SECRET_KEY"], salt="ilearn.auth")


def issue_token(user_id: str, token_version: int = 0) -> str:
    return _serializer().dumps(
        {"sub": user_id, "iat": int(time.time()), "v": int(token_version or 0)}
    )


def verify_token(token: str) -> str | None:
    """校验凭证：签名 + 过期 + 账号状态；成功返回 user_id，否则 None。

    除了签名，还要查一次库确认三件事 —— 账号存在、没被停用、凭证版本没被改密码
    或管理员强制下线轮换过。只验签名的话，7 天内泄露的旧凭证无法吊销。
    """
    try:
        data: Any = _serializer().loads(token, max_age=TOKEN_TTL_SECONDS)
    except (BadSignature, SignatureExpired):
        return None
    if not isinstance(data, dict):
        return None
    uid = str(data.get("sub") or "") or None
    if not uid:
        return None
    # 延迟导入：auth 模块被 web 层大量引用，避免模块级循环依赖
    from ..db import new_session
    from ..db.models import User

    try:
        with new_session() as s:
            user = s.get(User, uid)
            if user is None or int(getattr(user, "disabled", 0) or 0):
                return None
            if int(getattr(user, "token_version", 0) or 0) != int(data.get("v") or 0):
                return None
    except Exception:  # noqa: BLE001 - 库不可用按未登录处理，不能放行
        return None
    return uid


def extract_token() -> str:
    """按 Authorization: Bearer → cookie 的顺序取凭证。

    不再接受 ?token= ：凭证进 URL 会落到访问日志 / Referer / 浏览器历史里，
    流式接口也都走 fetch + header，没有必须放 query 的场景。
    """
    hdr = request.headers.get(TOKEN_HEADER, "")
    if hdr.startswith("Bearer "):
        return hdr[7:].strip()
    return request.cookies.get(TOKEN_COOKIE, "") or ""
