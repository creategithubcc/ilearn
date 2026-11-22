"""把历史「孤儿主题」（user_id 为空）认领给指定账号。

早期版本在对话 / 上传里建主题时漏写 user_id，这些主题对所有登录账号都不可见。
归属无法可靠推断，所以不做启动时自动回填，由运维显式认领：

    venv/bin/python claim_orphans.py --user admin --dry-run
    venv/bin/python claim_orphans.py --user admin --yes

只改 topic.user_id：其下的资料 / 概念 / 题目 / 报告都通过 topic_id 关联，
随主题一起恢复可见。按 user_id 直接挂账的表（学习者画像、掌握度、会话等）
不做推断，避免把别人的数据错认到某个账号名下。
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from sqlalchemy import select

BASE = Path(__file__).resolve().parent
os.chdir(BASE)
sys.path.insert(0, str(BASE))

from ilearn.config import Config  # noqa: E402
from ilearn.db import init_db, new_session  # noqa: E402
from ilearn.db.models import Topic, User  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser(description="认领 user_id 为空的历史孤儿主题")
    ap.add_argument("--user", required=True, help="认领目标账号的用户名")
    ap.add_argument("--yes", action="store_true", help="确认执行；不加则只预览")
    ap.add_argument("--dry-run", action="store_true", help="只预览，等同不加 --yes")
    args = ap.parse_args()

    cfg = Config.load()
    init_db(cfg)
    with new_session() as s:
        owner = s.scalar(select(User).where(User.username == args.user))
        if owner is None:
            print(f"账号不存在：{args.user}")
            return 2
        orphans = s.scalars(
            select(Topic).where((Topic.user_id == "") | (Topic.user_id.is_(None)))
        ).all()
        if not orphans:
            print("没有需要认领的孤儿主题。")
            return 0
        print(f"将把 {len(orphans)} 个孤儿主题认领给 {owner.username} ({owner.id})：")
        for t in orphans:
            print(f"  - {t.id}  {t.name}")
        if args.dry_run or not args.yes:
            print("\n未做修改。确认无误后加 --yes 执行。")
            return 0
        for t in orphans:
            t.user_id = owner.id
        s.commit()
        print(f"✓ 已认领 {len(orphans)} 个主题")
    return 0


if __name__ == "__main__":
    sys.exit(main())
