#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""重置 ilearn 的学习数据，相当于「恢复初始化状态」。

会清空所有业务数据（主题 / 概念 / 资料 / 真题 / 复习 / 实验记录 …）以及
每个账号的累计体验额度，但保留账号本身（user 表）、LLM 配置（data/config.json）
和数据库结构 —— 相当于账号还在、学习记录和体验次数重新归零。
确需连账号一起清空时，把 KEEP_TABLES 里的 "user" 去掉即可。

每次运行前会把 data 目录整体备份到 /tmp/ilearn-data-backup-<时间戳>，
万一需要回滚，直接把备份目录复制回去即可。

用法（在项目根目录 ilearn/ 下执行）：
    python3 reset_data.py                 # 交互确认 + 自动备份
    python3 reset_data.py --yes           # 跳过确认
    python3 reset_data.py --no-backup     # 不备份（更快，慎用）
    python3 reset_data.py --stop          # 开始前先停掉后台服务
    python3 reset_data.py --restart       # 清空后自动后台重启服务
    python3 reset_data.py --stop --restart --yes --no-backup   # 一条命令全自动
"""

import argparse
import datetime
import json
import os
import shutil
import sqlite3
import subprocess
import sys

ROOT = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(ROOT, "data")
DB = os.path.join(DATA, "ilearn.db")

# 保留的表：迁移版本 + 账号。
# 「清空业务数据」不该把 user 表（含密码哈希）一起删光；确需连账号一起清时，
# 再显式把 "user" 从这里去掉。
# quota_usage 不保留：它是账号的体验用量内容，重置后额度应从 0 重新计。
KEEP_TABLES = {"alembic_version", "user"}
# 保留的文件（配置与数据库本体不删，只清表内数据）。
# .secret_key 必须保留：删了所有已登录凭证立即失效，这不该是"清学习数据"的副作用。
KEEP_FILES = {"config.json", "ilearn.db", ".secret_key"}
# 需要清空内容的运行时目录（目录本身保留）；backups / uploads 一并清，
# 否则旧备份里的明文 key、旧资料会留在原地。
CLEAR_DIRS = {
    "uploads", "artifacts", "sources", "cache", "files", "backups",
    "tmp", "library", "passages", "vector", "embeddings",
    "indexes", "fts", "logs", "exports", "sessions",
}
# config.json.bak-* 之类的派生配置文件：重置时一并删掉（含历史明文 key）
CONFIG_BACKUP_PREFIX = "config.json.bak"
# 真实部署可能是 systemd + waitress-serve，不再只有 `python run.py --host`
SERVICE_PATTERNS = [r"run\.py", r"waitress-serve.*ilearn"]


def _is_service_running() -> bool:
    for pat in SERVICE_PATTERNS:
        try:
            out = subprocess.run(
                ["pgrep", "-f", pat], capture_output=True, text=True
            ).stdout.strip()
            if out:
                return True
        except Exception:
            continue
    return False


def _stop_service() -> None:
    print(">> 停止后台服务（systemd ilearn / run.py）…")
    if shutil.which("systemctl"):
        subprocess.run(["systemctl", "stop", "ilearn"], check=False)
    for pat in SERVICE_PATTERNS:
        subprocess.run(["pkill", "-f", pat], check=False)
    import time
    time.sleep(2)


def _start_service() -> None:
    # 优先交回 systemd（进程管理、重启策略都在它手里）
    if shutil.which("systemctl"):
        r = subprocess.run(["systemctl", "start", "ilearn"], capture_output=True)
        if r.returncode == 0:
            print(">> 已通过 systemctl 重启 ilearn")
            return
    log = os.path.join(DATA, "reset-restart.log")
    print(">> 后台重启服务 -> %s" % log)
    subprocess.Popen(
        ["python3", "run.py", "--host", "127.0.0.1", "--port", "8787"],
        cwd=ROOT,
        stdout=open(log, "w"),
        stderr=subprocess.STDOUT,
        stdin=subprocess.DEVNULL,
        start_new_session=True,
    )


def main() -> int:
    ap = argparse.ArgumentParser(description="重置 ilearn 学习数据（恢复初始化）")
    ap.add_argument("--yes", "-y", action="store_true", help="跳过确认")
    ap.add_argument("--no-backup", action="store_true", help="不做备份（慎用）")
    ap.add_argument("--stop", action="store_true", help="开始前先停止后台服务")
    ap.add_argument("--restart", action="store_true", help="清空后自动后台重启服务")
    args = ap.parse_args()

    if not os.path.isdir(DATA):
        print("找不到 data 目录：%s" % DATA, file=sys.stderr)
        return 1
    if not os.path.exists(DB):
        print("找不到数据库文件：%s" % DB, file=sys.stderr)
        return 1

    running = _is_service_running()
    if running and not args.stop:
        print("⚠ 检测到后台服务仍在运行，直接操作数据库可能被锁。")
        print("  建议加 --stop 让脚本自动停服，或先手动：pkill -f 'run.py --host'")
        if not args.yes:
            ans = input("仍要继续清空？(y/N) ").strip().lower()
            if ans != "y":
                print("已取消。")
                return 0

    if args.stop:
        _stop_service()

    # 1) 备份
    if not args.no_backup:
        ts = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
        bak = "/tmp/ilearn-data-backup-" + ts
        shutil.copytree(DATA, bak)
        os.chmod(bak, 0o700)  # 备份含数据库与密码哈希，别让其它本地用户读
        print("✓ 备份 -> %s" % bak)
    else:
        print("（跳过备份）")

    # 2) 清空所有业务表
    con = sqlite3.connect(DB)
    all_tables = [
        r[0]
        for r in con.execute(
            "select name from sqlite_master where type='table' and name not like 'sqlite_%'"
        )
    ]
    # FTS5 全文索引：虚拟表 + 其影子表(_data/_idx/... )无法用普通 delete 干净处理，
    # 且底层文件一旦损坏连 drop 都会被 FTS5 模块拦截。这里用 writable_schema 直接
    # 把 %_fts% 的 sqlite_master 条目一次性抹掉，再靠 vacuum 回收空间，
    # 应用启动时会用 CREATE VIRTUAL TABLE IF NOT EXISTS 完整重建。
    fts_tables = [t for t in all_tables if "_fts" in t]
    if fts_tables:
        con.execute("PRAGMA writable_schema=ON")
        # LIKE 里的 `_` 是单字符通配符，'%_fts%' 会误伤名字随便带 xfts 的表；
        # GLOB 的 `_` 是字面量，精确匹配 idx_fts 这类名字。
        con.execute("DELETE FROM sqlite_master WHERE name GLOB '*_fts*'")
        con.execute("PRAGMA writable_schema=OFF")
        for t in fts_tables:
            print("  ✓ 删除 FTS 索引 %s（应用启动时会重建）" % t)

    tables = [t for t in all_tables if t not in KEEP_TABLES and "_fts" not in t]

    counts = {}
    for t in tables:
        try:
            counts[t] = con.execute('select count(*) from "%s"' % t).fetchone()[0]
        except Exception:
            counts[t] = -1

    total_rows = sum(n for n in counts.values() if n > 0)
    for t, n in counts.items():
        if n > 0:
            print("  清空 %-24s %d 行" % (t, n))

    for t in tables:
        try:
            con.execute('delete from "%s"' % t)
        except Exception as exc:
            print("  ✗ 失败 %s: %s" % (t, exc))
    try:
        con.execute("delete from sqlite_sequence")
    except Exception:
        pass
    con.commit()
    con.execute("vacuum")
    con.close()
    print("✓ 已清空 %d 张表，共 %d 行业务数据" % (len([n for n in counts.values() if n > 0]), total_rows))

    # 3) 清理运行时目录（保留目录本身，清空内容）
    removed = 0
    for n in sorted(os.listdir(DATA)):
        p = os.path.join(DATA, n)
        if os.path.isdir(p) and n in CLEAR_DIRS:
            for f in os.listdir(p):
                fp = os.path.join(p, f)
                try:
                    shutil.rmtree(fp) if os.path.isdir(fp) else os.remove(fp)
                    removed += 1
                except Exception:
                    pass
        elif n.startswith(CONFIG_BACKUP_PREFIX):
            try:
                os.remove(p)
                removed += 1
            except Exception:
                pass
    print("✓ 清理运行时文件 %d 个（保留 config.json 与目录结构）" % removed)

    # 4) 确认 LLM 配置仍在
    cfg = os.path.join(DATA, "config.json")
    if os.path.exists(cfg):
        try:
            d = json.load(open(cfg))
            l = d.get("llm", {})
            print("✓ LLM 配置保留：provider=%s model=%s key=%s"
                  % (l.get("provider"), l.get("model"), "已设" if l.get("api_key") else "未设"))
        except Exception:
            print("⚠ 无法读取 config.json，请确认 LLM 配置")
    else:
        print("⚠ 未找到 config.json（首次启动会进入初始化向导）")

    if args.restart:
        _start_service()
        import time
        time.sleep(8)
        import urllib.request
        try:
            code = urllib.request.urlopen("http://127.0.0.1:8787/", timeout=5).getcode()
            print("✓ 服务已重启，首页 HTTP %s" % code)
        except Exception as exc:
            print("⚠ 服务可能还在启动：%s" % exc)

    print("\n完成。网站已恢复到初始状态（无主题、无资料、无复习数据）。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
