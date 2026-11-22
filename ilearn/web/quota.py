"""账号辅助判断：免额度身份 + 每日注册上限。

每功能累计次数配额已从正式代码移除（备份在仓库根目录的【备份】文件夹，
需要时把对应 .py 拷回即可）。现在账号唯一的额度是 char_budget，
由 web/__init__.py 的账号熔断统一拦截；这里只剩两个与模型额度无关的判断。

所有函数都接收一个 SQLAlchemy Session `s`，由调用方用 deps.db() 提供事务。
"""

from __future__ import annotations

from sqlalchemy import func, select

from ..db.models import User


def is_exempt(s, uid: str) -> bool:
    """并发与限流豁免：管理员或被显式标记 quota_exempt 的用户。

    注意：累计字符预算（char_budget）的熔断不经过这里，管理员与普通账号
    一样受 200,000 字符上限约束；只有 quota_exempt 标记才能免预算。
    """
    if not uid:
        return False
    user = s.get(User, uid)
    if user is None:
        return False
    return bool(user.is_admin) or bool(user.quota_exempt)


def daily_registrations(s, since) -> int:
    """统计 since（naive UTC 今日 0 点）以来的注册人数。

    这条是防刷注册的看门限，与其他额度无关：注册仍然是
    「每天最多 N 个 + 每 IP 5 个」，否则一个脚本就能刷满账号。
    """
    return int(
        s.scalar(select(func.count()).select_from(User).where(User.created_at >= since))
        or 0
    )
