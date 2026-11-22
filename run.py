#!/usr/bin/env python3
"""启动入口：python run.py [--port 8787]

单端口同时提供：页面 + REST API + SSE 活动流。
"""

from __future__ import annotations

import argparse
import os

from ilearn.config import Config
from ilearn.web import create_app


def main() -> None:
    ap = argparse.ArgumentParser(prog="ilearn", description="ilearn 交互学习系统")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8787)
    ap.add_argument("--data-dir", default=None, help="数据目录，默认 ./data")
    ap.add_argument("--db", default=None, help="SQLAlchemy URL，默认 sqlite:///data/ilearn.db")
    ap.add_argument("--debug", action="store_true")
    ap.add_argument("--no-engine", action="store_true", help="不启动后台引擎")
    args = ap.parse_args()

    # --debug 会启用 Werkzeug 交互式调试器（可远程执行任意代码），绑定到非本机
    # 地址等于对公网/LAN 开放 RCE。本地调试应绑定 127.0.0.1；确需远程调试时，
    # 显式设 ILEARN_ALLOW_DEBUG=1 兜底（仍有风险，仅限受信任内网）。
    if args.debug and args.host not in ("127.0.0.1", "localhost", "::1"):
        if os.environ.get("ILEARN_ALLOW_DEBUG", "").strip().lower() not in ("1", "true", "yes"):
            print(
                "错误：--debug 会启用 Werkzeug 调试器（可远程执行代码），不能绑定到非本机地址。\n"
                "      本地调试请去掉 --host 或用 --host 127.0.0.1；\n"
                "      确需远程调试请设 ILEARN_ALLOW_DEBUG=1（仅限受信任内网）。"
            )
            raise SystemExit(2)

    cfg = Config.load(data_dir=args.data_dir, db_url=args.db)
    cfg.debug = args.debug
    app = create_app(cfg, start_engine=not args.no_engine)

    print("=" * 56)
    print(" ilearn · 交互学习系统")
    print(f" 地址     http://{args.host}:{args.port}")
    print(f" 数据目录 {cfg.data_dir}")
    print(f" 数据库   {cfg.db_url}")
    print(
        f" LLM      {cfg.llm.provider}/{cfg.llm.model}"
        + ("" if cfg.llm.api_key else "  （未配置，走 Echo 占位）")
    )
    print("=" * 56)

    app.run(
        host=args.host,
        port=args.port,
        debug=args.debug,
        threaded=True,  # SSE 每连接一线程
        use_reloader=args.debug,
    )


if __name__ == "__main__":
    main()
