"""数据库装配：engine / session / 建表 / SQLite 调优。

SQLite 与 MySQL 只差一个 db_url；FTS 差异在 retrieval/ 里吸收。
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

from sqlalchemy import Engine, create_engine, event, text
from sqlalchemy.orm import Session, sessionmaker

from ..config import Config
from .base import Base
from .models import *  # noqa: F401,F403  注册全部模型

_engine: Engine | None = None
_session_factory: sessionmaker[Session] | None = None


def build_engine(cfg: Config) -> Engine:
    if cfg.is_sqlite:
        eng = create_engine(
            cfg.db_url,
            future=True,
            # Flask 多线程 + 后台引擎线程会共用连接
            connect_args={"check_same_thread": False, "timeout": 30},
        )

        @event.listens_for(eng, "connect")
        def _sqlite_pragmas(dbapi_conn, _record):  # type: ignore[no-untyped-def]
            cur = dbapi_conn.cursor()
            cur.execute("PRAGMA journal_mode=WAL")
            cur.execute("PRAGMA foreign_keys=ON")
            # 后台 book / chain 任务会短暂持有写事务；等锁 30s 而不是 5s 后直接
            # 抛 database is locked（会让前台出题等写接口偶发 500）
            cur.execute("PRAGMA busy_timeout=30000")
            cur.execute("PRAGMA synchronous=NORMAL")
            cur.close()

        return eng

    return create_engine(cfg.db_url, future=True, pool_pre_ping=True, pool_recycle=3600)


def init_db(cfg: Config) -> Engine:
    """建表 + 建全文索引 + 配额迁移。幂等，可反复调用。"""
    global _engine, _session_factory
    if _engine is None:
        _engine = build_engine(cfg)
        _session_factory = sessionmaker(
            bind=_engine, expire_on_commit=False, future=True
        )
    Base.metadata.create_all(_engine)
    _ensure_fulltext(_engine, cfg)
    _migrate_user_quota_exempt(_engine)
    _migrate_llm_usage_owner(_engine)
    _migrate_topic_concept_target(_engine)
    _migrate_conversation_user_id(_engine)
    _migrate_term_adopt(_engine)
    _migrate_work_owner(_engine)
    _migrate_work_progress(_engine)
    _migrate_user_token_version(_engine)
    _migrate_fts_cjk(_engine, cfg)
    _backfill_attempt_user(_engine)
    return _engine


def _backfill_attempt_user(eng: Engine) -> None:
    """幂等回填历史作答归属：以前 examiner 写 Attempt 时漏了 user_id。

    后台任务没有 request context，归属只能从 Question.topic_id → Topic.user_id 反推；
    推不出来的历史行保持空值，由查询侧按 uid 过滤自然排除。
    """
    from sqlalchemy import inspect

    if not {"attempt", "question", "topic"}.issubset(set(inspect(eng).get_table_names())):
        return
    with eng.begin() as conn:
        rows = conn.execute(
            text(
                "SELECT a.id, q.topic_id FROM attempt a "
                "JOIN question q ON q.id = a.question_id "
                "WHERE a.user_id IS NULL OR a.user_id = ''"
            )
        ).all()
        for aid, tid in rows:
            if not tid:
                continue
            owner = conn.execute(
                text("SELECT user_id FROM topic WHERE id = :tid"), {"tid": tid}
            ).scalar()
            if owner:
                conn.execute(
                    text("UPDATE attempt SET user_id = :uid WHERE id = :aid"),
                    {"uid": owner, "aid": aid},
                )


def _migrate_user_quota_exempt(eng: Engine) -> None:
    """幂等迁移：给 user 表补 quota_exempt 列。

    种子账号（admin/alice/bob）只在**第一次补列**时置为免额度；之后重启不再覆盖，
    否则运维手工把某个账号改回 0 会被每次启动强行改回去。
    """
    from sqlalchemy import inspect, text

    cols = {c["name"] for c in inspect(eng).get_columns("user")}
    if "quota_exempt" not in cols:
        with eng.begin() as conn:
            conn.execute(
                text("ALTER TABLE user ADD COLUMN quota_exempt INTEGER NOT NULL DEFAULT 0")
            )
            conn.execute(
                text("UPDATE user SET quota_exempt = 1 WHERE username IN (:a, :b, :c)"),
                {"a": "admin", "b": "alice", "c": "bob"},
            )


def _migrate_user_token_version(eng: Engine) -> None:
    """幂等迁移：账号补 token_version / disabled。

    token_version 让「改密码 / 管理员强制下线」能吊销此前签发的所有凭证；
    disabled 是管理员停用账号的开关（被停用后登录与已有凭证都立即失效）。
    """
    from sqlalchemy import inspect, text

    cols = {c["name"] for c in inspect(eng).get_columns("user")}
    with eng.begin() as conn:
        if "token_version" not in cols:
            conn.execute(
                text("ALTER TABLE user ADD COLUMN token_version INTEGER NOT NULL DEFAULT 0")
            )
        if "disabled" not in cols:
            conn.execute(
                text("ALTER TABLE user ADD COLUMN disabled INTEGER NOT NULL DEFAULT 0")
            )


def _migrate_fts_cjk(eng: Engine, cfg: Config) -> None:
    """一次性重建中文全文索引（每字一个 token）。

    旧索引按 unicode61 把整段中文存成单 token，查"分歧"永远查不到。
    新写入由 hybrid.index_passage 负责拆字，这里只把历史段落重灌一遍；
    用 _ilearn_meta 记标记，之后启动不再重扫。
    """
    if not cfg.is_sqlite:
        return
    from ..textnorm import space_cjk

    with eng.begin() as conn:
        conn.execute(
            text(
                "CREATE TABLE IF NOT EXISTS _ilearn_meta "
                "(key TEXT PRIMARY KEY, value TEXT)"
            )
        )
        done = conn.execute(
            text("SELECT value FROM _ilearn_meta WHERE key = 'fts_cjk_v1'")
        ).scalar()
        if done:
            return
        try:
            rows = conn.execute(
                text("SELECT id, source_id, text FROM passage")
            ).all()
            conn.execute(text("DELETE FROM passage_fts"))
            conn.executemany(
                text(
                    "INSERT INTO passage_fts (passage_id, source_id, text) "
                    "VALUES (:p, :s, :t)"
                ),
                [
                    {"p": pid, "s": sid, "t": space_cjk(txt or "")}
                    for pid, sid, txt in rows
                ],
            )
            conn.execute(
                text(
                    "INSERT OR REPLACE INTO _ilearn_meta (key, value) "
                    "VALUES ('fts_cjk_v1', '1')"
                )
            )
        except Exception:  # noqa: BLE001 - 没有 FTS5 时沿用 LIKE 兜底
            pass


def _migrate_llm_usage_owner(eng: Engine) -> None:
    """幂等迁移：账本补 user_id / profile / reasoning_effort，历史行保留空值。

    老库没有归属列，只能按全库看；新调用由 llm 客户端统一写入归属与档位。
    """
    from sqlalchemy import inspect, text

    cols = {c["name"] for c in inspect(eng).get_columns("llm_usage")}
    with eng.begin() as conn:
        for col in ("user_id", "profile", "reasoning_effort"):
            if col not in cols:
                conn.execute(
                    text(f"ALTER TABLE llm_usage ADD COLUMN {col} VARCHAR(64) DEFAULT ''")
                )
        conn.execute(
            text("CREATE INDEX IF NOT EXISTS ix_llm_usage_user ON llm_usage (user_id)")
        )


def _migrate_topic_concept_target(eng: Engine) -> None:
    """幂等迁移：主题补「本次生成多少个知识点」列。

    老库没有这一列，历史主题按默认 20 处理；新主题由 /api/topics 写入用户选的 10/20/30。
    """
    from sqlalchemy import inspect, text

    cols = {c["name"] for c in inspect(eng).get_columns("topic")}
    if "concept_target" not in cols:
        with eng.begin() as conn:
            conn.execute(
                text("ALTER TABLE topic ADD COLUMN concept_target INTEGER NOT NULL DEFAULT 20")
            )
    with eng.begin() as conn:
        conn.execute(
            text("UPDATE topic SET concept_target = 20 WHERE concept_target IS NULL OR concept_target <= 0")
        )


def _migrate_conversation_user_id(eng: Engine) -> None:
    """幂等迁移：给 conversation 表补 user_id 列与索引。

    旧库没有归属列，历史行保留 NULL（对所有人不可见），新会话由接口写入当前账号。
    用 inspector 先查再 ALTER，重复启动不会报错。
    """
    from sqlalchemy import inspect, text

    cols = {c["name"] for c in inspect(eng).get_columns("conversation")}
    if "user_id" not in cols:
        with eng.begin() as conn:
            conn.execute(text("ALTER TABLE conversation ADD COLUMN user_id VARCHAR(64)"))
    with eng.begin() as conn:
        conn.execute(
            text("CREATE INDEX IF NOT EXISTS ix_conversation_user ON conversation (user_id)")
        )


def _migrate_term_adopt(eng: Engine) -> None:
    """幂等迁移：术语图谱「加入学习舱」所需的两列。

    concept.source_chain_id 记录概念来自哪张图谱；term_chain.adopted_topic_id
    记录该图谱已加入的专题，供图谱页回跳与重复加入时复用。
    """
    from sqlalchemy import inspect

    for table, col in (
        ("concept", "source_chain_id"),
        ("term_chain", "adopted_topic_id"),
    ):
        cols = {c["name"] for c in inspect(eng).get_columns(table)}
        if col not in cols:
            with eng.begin() as conn:
                conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {col} VARCHAR(64)"))


def _migrate_work_owner(eng: Engine) -> None:
    """幂等迁移：work_item 补发起人列。

    「后台任务」指示器只展示当前账号自己的任务，队列本身仍然是全局的。
    历史任务没有发起人，按 topic 归属在查询侧兜底（见 api/system.py::jobs）。
    """
    from sqlalchemy import inspect, text

    cols = {c["name"] for c in inspect(eng).get_columns("work_item")}
    if "user_id" not in cols:
        with eng.begin() as conn:
            conn.execute(text("ALTER TABLE work_item ADD COLUMN user_id VARCHAR(64)"))
    with eng.begin() as conn:
        conn.execute(
            text("CREATE INDEX IF NOT EXISTS ix_work_item_user ON work_item (user_id)")
        )


def _migrate_work_progress(eng: Engine) -> None:
    """幂等迁移：work_item 补进度列（后台任务浮层画进度条）。"""
    from sqlalchemy import inspect, text

    cols = {c["name"] for c in inspect(eng).get_columns("work_item")}
    if "progress_json" not in cols:
        with eng.begin() as conn:
            conn.execute(text("ALTER TABLE work_item ADD COLUMN progress_json TEXT"))


def get_engine() -> Engine:
    if _engine is None:
        raise RuntimeError("db 未初始化，请先调用 init_db(cfg)")
    return _engine


def get_session_factory() -> sessionmaker[Session]:
    if _session_factory is None:
        raise RuntimeError("db 未初始化，请先调用 init_db(cfg)")
    return _session_factory


@contextmanager
def session_scope() -> Iterator[Session]:
    """一个事务作用域。正常退出 commit，异常 rollback。"""
    factory = get_session_factory()
    s = factory()
    try:
        yield s
        s.commit()
    except Exception:
        s.rollback()
        raise
    finally:
        s.close()


def new_session() -> Session:
    return get_session_factory()()


def _ensure_fulltext(eng: Engine, cfg: Config) -> None:
    """SQLite 建 FTS5 虚表；MySQL 建 FULLTEXT 索引（失败则降级 LIKE）。"""
    if cfg.is_sqlite:
        stmts = [
            "CREATE VIRTUAL TABLE IF NOT EXISTS passage_fts USING fts5("
            "passage_id UNINDEXED, source_id UNINDEXED, text, "
            "tokenize='unicode61')",
        ]
    else:
        # MySQL 的全文索引：InnoDB 支持，MariaDB 也支持；建不上不影响启动。
        stmts = [
            "CREATE FULLTEXT INDEX ix_passage_text_ft ON passage (text)",
        ]
    with eng.begin() as conn:
        for s in stmts:
            try:
                conn.execute(text(s))
            except Exception:  # noqa: BLE001 - 索引已存在 / 引擎不支持，都放行
                pass
