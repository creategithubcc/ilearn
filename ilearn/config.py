"""配置：环境变量 > data/config.json > 默认值。

数据库只需改 db_url：
    SQLite（默认）  sqlite:////abs/path/data/ilearn.db
    MySQL           mysql+pymysql://user:pass@127.0.0.1:3306/ilearn?charset=utf8mb4
"""

from __future__ import annotations

import dataclasses
import json
import os
import pathlib
import secrets

# 项目根（ilearn/ 的上一级），data/ 默认落在这里
PROJECT_ROOT = pathlib.Path(__file__).resolve().parents[1]
DEFAULT_DATA_DIR = PROJECT_ROOT / "data"


def _default_sqlite_url(data_dir: pathlib.Path) -> str:
    return f"sqlite:///{data_dir / 'ilearn.db'}"


def _sections(cls, raw):
    """从 config.json 的某个段落构造配置对象。

    手改配置是常态：段落写成 [] / 字符串、或带了拼错的键，都不能让进程
    起不来。未知键直接忽略，非对象按默认值处理。
    """
    if not isinstance(raw, dict):
        return cls()
    names = {f.name for f in dataclasses.fields(cls)}
    obj = cls(**{k: v for k, v in raw.items() if k in names})
    # JSON 里把 10 写成 "10" 很常见；数值字段统一转回数字，避免
    # `"10" <= 0` 这类比较在运行时 TypeError。
    for f in dataclasses.fields(obj):
        if f.type in ("int", int):
            if isinstance(getattr(obj, f.name), str):
                try:
                    setattr(obj, f.name, int(float(getattr(obj, f.name))))
                except ValueError:
                    setattr(obj, f.name, f.default)
        elif f.type in ("float", float):
            if isinstance(getattr(obj, f.name), str):
                try:
                    setattr(obj, f.name, float(getattr(obj, f.name)))
                except ValueError:
                    setattr(obj, f.name, f.default)
    return obj


def _load_or_create_secret(data_dir: pathlib.Path) -> str:
    """签名密钥：环境变量 > data/.secret_key（首次自动生成）> 进程内随机值。

    以前没设环境变量时会退化成公开固定值 `ilearn-dev-secret`：任何人都能照这个
    密钥签一条 sub=管理员 id 的凭证，等于没有鉴权。现在首次启动自动生成随机
    密钥并以 600 权限落盘（换机器/清数据后旧凭证自动全部失效）。
    """
    env = (os.environ.get("ILEARN_SECRET_KEY") or "").strip()
    if env:
        return env
    path = data_dir / ".secret_key"
    try:
        if path.exists():
            saved = path.read_text(encoding="utf-8").strip()
            if len(saved) >= 32:
                return saved
        value = secrets.token_urlsafe(48)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(value, encoding="utf-8")
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
        return value
    except OSError:
        # 数据目录不可写：至少用进程内随机值，绝不能再退回公开常量
        return secrets.token_urlsafe(48)


@dataclasses.dataclass
class LLMConfig:
    """LLM provider。

    provider=echo 时不发任何网络请求，返回结构化占位文本，
    用于没配 key 也能把全链路跑通。
    """

    provider: str = "openai"  # echo | openai
    # 中性默认值：任何兼容 OpenAI 协议的端点都可以，用环境变量覆盖
    base_url: str = "https://api.openai.com/v1"
    api_key: str = ""  # 只走环境变量 ILEARN_LLM_API_KEY，绝不写盘
    model: str = "gpt-4o-mini"
    temperature: float = 0.2
    timeout: int = 120
    max_retries: int = 2
    # 推理强度：low|medium|high|none
    # 推理型模型默认会把大部分 token 花在「思考」上：同一问题下 low 比默认
    # 省一半以上输出。留空 / none 表示不发送该参数（端点不支持时用它）。
    reasoning_effort: str = "low"


@dataclasses.dataclass
class EngineConfig:
    """后台引擎。ARTEX 的 planner loop 在这里是线程版。"""

    enabled: bool = True
    heartbeat_seconds: int = 600  # 心跳兜底，10 分钟
    debounce_seconds: float = 2.0  # 合并突发事件
    workers: int = 3  # worker 线程池大小
    idle_sleep_seconds: float = 0.5


@dataclasses.dataclass
class QuotaConfig:
    """账号额度：只有 char_budget 一道硬额度。

    - `char_budget`：每个普通账号累计允许消耗的模型字符数（输入+输出），
      用完整个账号即停用（web/__init__.py 的账号熔断）；0 表示不限制。
    - 仅显式标记 quota_exempt 的账号不受 char_budget 约束；管理员同样受限。
    - 唯一按天计算的是 daily_register_limit：防刷注册的看门限，与模型额度无关。

    每功能累计次数配额已从正式代码移除；需要时从仓库根目录的【备份】文件夹
    把相关 .py 拷回即可恢复。
    """

    char_budget: int = 200_000  # 每账号累计模型字符预算（≈5 万 token）
    daily_register_limit: int = 200  # 每日注册上限（开放注册用，防刷）


@dataclasses.dataclass
class Config:
    data_dir: pathlib.Path
    db_url: str
    secret_key: str
    llm: LLMConfig
    engine: EngineConfig
    quota: QuotaConfig
    debug: bool = False
    # 第二套 LLM：自助注册账号使用，默认与主档位指向同一端点（共用 key）。
    # 主配置（llm）给管理员 / quota_exempt 账号；两套都靠环境变量注入 key，绝不落盘。
    # 用户档位的推理强度默认与主档位一致（加载时继承）；需要单独计量时，
    # 另设 ILEARN_LLM_GUEST_* 覆盖。
    llm_guest: LLMConfig = dataclasses.field(default_factory=LLMConfig)

    @property
    def upload_dir(self) -> pathlib.Path:
        return self.data_dir / "uploads"

    @property
    def config_path(self) -> pathlib.Path:
        return self.data_dir / "config.json"

    @property
    def is_sqlite(self) -> bool:
        return self.db_url.startswith("sqlite")

    def ensure_dirs(self) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.upload_dir.mkdir(parents=True, exist_ok=True)

    def save(self) -> None:
        """把可改动项（LLM 等）写回 data/config.json。

        安全：api_key 绝不落盘，只走环境变量 ILEARN_LLM_API_KEY。
        """
        self.ensure_dirs()
        llm_dict = dataclasses.asdict(self.llm)
        llm_dict.pop("api_key", None)  # 密钥不写盘
        guest_dict = dataclasses.asdict(self.llm_guest)
        guest_dict.pop("api_key", None)  # 第二套 key 同样不写盘
        payload = {
            "llm": llm_dict,
            "llm_guest": guest_dict,
            "engine": dataclasses.asdict(self.engine),
            "quota": dataclasses.asdict(self.quota),
        }
        # 默认 SQLite 路径不写盘：写死绝对路径会让整个 data/ 目录换机器就不可用。
        if self.db_url != _default_sqlite_url(self.data_dir):
            payload["db_url"] = self.db_url
        self.config_path.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
        )

    @classmethod
    def load(
        cls,
        data_dir: str | os.PathLike | None = None,
        db_url: str | None = None,
        **overrides,
    ) -> "Config":
        d = pathlib.Path(data_dir) if data_dir else DEFAULT_DATA_DIR
        d = d.expanduser().resolve()
        cfg_path = d / "config.json"

        file_cfg: dict = {}
        if cfg_path.exists():
            try:
                file_cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                file_cfg = {}

        file_url = str(file_cfg.get("db_url") or "")
        if file_url.startswith("sqlite") and not (
            db_url or os.environ.get("ILEARN_DB_URL")
        ):
            # SQLite 只认配置里的**文件名**，目录跟着当前 data_dir 走：
            # 老配置里写死的绝对路径换机器后不再指向不存在的目录。
            name = pathlib.Path(file_url.replace("sqlite:///", "", 1)).name
            file_url = f"sqlite:///{d / name}" if name else ""
        url = (
            db_url
            or os.environ.get("ILEARN_DB_URL")
            or file_url
            or _default_sqlite_url(d)
        )

        llm_cfg = _sections(LLMConfig, file_cfg.get("llm"))
        if os.environ.get("ILEARN_LLM_PROVIDER"):
            llm_cfg.provider = os.environ["ILEARN_LLM_PROVIDER"]
        if os.environ.get("ILEARN_LLM_BASE_URL"):
            llm_cfg.base_url = os.environ["ILEARN_LLM_BASE_URL"]
        if os.environ.get("ILEARN_LLM_API_KEY"):
            llm_cfg.api_key = os.environ["ILEARN_LLM_API_KEY"]
        if os.environ.get("ILEARN_LLM_MODEL"):
            llm_cfg.model = os.environ["ILEARN_LLM_MODEL"]

        # 第二套：自助注册账号（默认继承主档位的端点与模型）。
        # 文件里没有 llm_guest 时走内置默认值，再由 ILEARN_LLM_GUEST_* 覆盖。
        guest_defaults = {
            "base_url": llm_cfg.base_url,
            "model": llm_cfg.model,
            # 默认与主档位一致。以前这里固定 none（不发送 reasoning_effort），
            # 但推理型端点收到「不指定」会回落到自己的默认档（往往很高），
            # 结果用户档位比管理员多花几倍思考 token、首字明显更慢。
            "reasoning_effort": llm_cfg.reasoning_effort,
        }
        guest_cfg = _sections(
            LLMConfig, {**guest_defaults, **(file_cfg.get("llm_guest") or {})}
            if isinstance(file_cfg.get("llm_guest"), dict) else guest_defaults
        )
        for field, var in (
            ("provider", "ILEARN_LLM_GUEST_PROVIDER"),
            ("base_url", "ILEARN_LLM_GUEST_BASE_URL"),
            ("api_key", "ILEARN_LLM_GUEST_API_KEY"),
            ("model", "ILEARN_LLM_GUEST_MODEL"),
            ("reasoning_effort", "ILEARN_LLM_GUEST_REASONING_EFFORT"),
        ):
            if os.environ.get(var):
                setattr(guest_cfg, field, os.environ[var])
        if not guest_cfg.api_key:
            # 没有单独的 guest key 时共用主档位密钥：两档只是模型/参数分流，
            # 少维护一份密钥，也避免误用旧的第三方 key
            guest_cfg.api_key = llm_cfg.api_key
        for field, var, cast in (
            ("temperature", "ILEARN_LLM_GUEST_TEMPERATURE", float),
            ("timeout", "ILEARN_LLM_GUEST_TIMEOUT", int),
            ("max_retries", "ILEARN_LLM_GUEST_MAX_RETRIES", int),
        ):
            if os.environ.get(var):
                try:
                    setattr(guest_cfg, field, cast(os.environ[var]))
                except ValueError:
                    pass

        # 两档的思考强度默认一致：用户档位不再被强制改成 none。
        # 若第二套接的是不认识该参数的第三方端点，显式设
        # ILEARN_LLM_GUEST_REASONING_EFFORT=none 即可（_add_effort 不会发送）。
        # ILEARN_LLM_GUEST_ALLOW_THINK 保留为兼容开关：设成 0 可强制关闭。
        if os.environ.get("ILEARN_LLM_GUEST_ALLOW_THINK") == "0":
            guest_cfg.reasoning_effort = "none"

        eng_cfg = _sections(EngineConfig, file_cfg.get("engine"))

        # 兼容旧配置里的日额度键 daily_chars：它现在叫 char_budget（累计口径）
        quota_raw = dict(file_cfg.get("quota") or {}) if isinstance(file_cfg.get("quota"), dict) else {}
        if "char_budget" not in quota_raw and "daily_chars" in quota_raw:
            quota_raw["char_budget"] = quota_raw["daily_chars"]
        quota_cfg = _sections(QuotaConfig, quota_raw)
        if os.environ.get("ILEARN_DAILY_REGISTER_LIMIT"):
            try:
                quota_cfg.daily_register_limit = int(os.environ["ILEARN_DAILY_REGISTER_LIMIT"])
            except ValueError:
                pass

        cfg = cls(
            data_dir=d,
            db_url=url,
            secret_key=_load_or_create_secret(d),
            llm=llm_cfg,
            engine=eng_cfg,
            quota=quota_cfg,
            llm_guest=guest_cfg,
        )
        cfg.ensure_dirs()
        return cfg
