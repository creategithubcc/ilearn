"""交互学习系统（ilearn）。

分层（越往下越不依赖 Web 框架）：

    web/         Flask：HTTP + REST + SSE + 页面      ← 唯一与 Flask 耦合的层
    agents/      十二个角色：librarian / tutor / critic / book ...
    engine/      事件总线 + planner loop + worker pool + CAS
    llm/         LLM provider 抽象（OpenAI 兼容 / Echo）
    retrieval/   混合检索（SQLite FTS5 / MySQL FULLTEXT / LIKE 兜底）
    ingest/      解析、分块、去重
    db/          SQLAlchemy 模型与会话（三图一链）
    config.py    配置

换 FastAPI / Quart 只需重写 web/ 一层。
"""

__version__ = "0.1.0"
