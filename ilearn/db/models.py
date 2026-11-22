"""三图一链的数据模型。

知识图    concept / concept_edge / route / claim
证据图    source / passage / evidence
学习者图  learner_profile / learner_concept / misconception
问题链    question / rubric / rubric_criterion / attempt / review_item
          + artifact / correction（产物与更正账本）
引擎      topic / work_item / event

字段口径见设计文档第 3 节。骨架阶段字段先全建出来，逻辑后面逐块填。
"""

from __future__ import annotations

import datetime
import enum

from sqlalchemy import (
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .base import (
    LONG,
    MID,
    SHORT,
    Base,
    JSONText,
    TimestampMixin,
    new_id,
    utcnow,
)


# --------------------------------------------------------------------------
# 枚举：统一写成 str enum，存库即字面量，避免 MySQL ENUM 迁移地狱
# --------------------------------------------------------------------------


class ContentType(str, enum.Enum):
    """concept.content_type —— 决定学习方法路由（文档 6.6）。"""

    FACT = "fact"
    MECHANISM = "mechanism"
    COMPARISON = "comparison"
    PROCEDURE = "procedure"
    JUDGMENT = "judgment"
    EXPRESSION = "expression"


class GoalRelevance(str, enum.Enum):
    MUST = "must"
    NICE = "nice"
    NOT_NOW = "not_now"


class ClaimType(str, enum.Enum):
    FACT = "fact"
    MECHANISM = "mechanism"
    COMPARISON = "comparison"
    PREDICTION = "prediction"


class ClaimStatus(str, enum.Enum):
    SUPPORTED = "supported"
    CONTESTED = "contested"
    UNSUPPORTED = "unsupported"


class EvidenceLevel(str, enum.Enum):
    """E0 模型先验 → E4 对齐实验 + 足够 trial。"""

    E0 = "E0"
    E1 = "E1"
    E2 = "E2"
    E3 = "E3"
    E4 = "E4"


class Annotation(str, enum.Enum):
    """面向用户的四类标注（文档 3.5）。没有引用就不得标 observed。"""

    OBSERVED = "observed"
    INFERRED = "inferred"
    EXTERNAL = "external"
    JUDGMENT = "judgment"


class QuestionType(str, enum.Enum):
    """七种题型（文档 6.4）。"""

    MCQ = "mcq"
    CLOZE = "cloze"
    JUDGE = "judge"
    OPEN = "open"
    SPOT_ERROR = "spot_error"
    CASE = "case"
    TEACHBACK = "teachback"


class QuestionContext(str, enum.Enum):
    DIAGNOSTIC = "diagnostic"
    PRACTICE = "practice"
    REVIEW = "review"
    INTERVIEW = "interview"


class WorkState(str, enum.Enum):
    OPEN = "open"
    RUNNING = "running"
    DONE = "done"
    FAILED = "failed"


# --------------------------------------------------------------------------
# 顶层容器
# --------------------------------------------------------------------------


class User(Base, TimestampMixin):
    """登录账号。密码永不明文，只存 bcrypt 哈希。

    username 的唯一约束落在数据库上，避免同名账号并存。
    is_admin 决定能否创建/删除其它账号 —— 不开放自助注册，
    首次初始化时创建的第一个账号自动成为管理员。
    """

    __tablename__ = "user"

    id: Mapped[str] = mapped_column(String(SHORT), primary_key=True, default=lambda: new_id("usr"))
    username: Mapped[str] = mapped_column(String(MID), default="", nullable=False, unique=True)
    password_hash: Mapped[str] = mapped_column(Text, default="")
    is_admin: Mapped[int] = mapped_column(Integer, default=0)
    # 1=免额度（不限 token）。现有 admin/alice/bob 通过迁移置 1；后台建号可传该标记。
    quota_exempt: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    # 凭证版本：改密码 / 管理员踢下线时 +1，旧凭证立刻失效（见 web/auth.py）
    token_version: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    # 1=已停用：不能登录，已签发的凭证也立即失效
    disabled: Mapped[int] = mapped_column(Integer, default=0, nullable=False)


class Topic(Base, TimestampMixin):
    """一个学习主题（对应 ARTEX 的一个 task）。三图都挂在它下面。

    user_id 是按账号隔离数据的锚点：概念 / 资料 / claim / 题库 / 报告 / 对话
    全都通过 topic_id 间接挂在这里，所以把主题按归属切开，下游就自动跟着隔离。
    """

    __tablename__ = "topic"
    __table_args__ = (Index("ix_topic_user", "user_id"),)

    id: Mapped[str] = mapped_column(String(SHORT), primary_key=True, default=lambda: new_id("tpc"))
    user_id: Mapped[str] = mapped_column(String(SHORT), default="", nullable=False)
    name: Mapped[str] = mapped_column(String(MID), nullable=False)
    one_line: Mapped[str] = mapped_column(Text, default="")
    goal_type: Mapped[str] = mapped_column(String(SHORT), default="")  # map|paper|selection|project
    # 本次地图要生成的知识点数（首次引导里选 10 / 20 / 30），建图按它裁剪
    concept_target: Mapped[int] = mapped_column(Integer, default=20)
    status: Mapped[str] = mapped_column(String(SHORT), default="active")  # active|archived
    # 60 秒领域地图的 JSON 快照（routes / concepts / hotspots / misconception）
    map_json: Mapped[dict | None] = mapped_column(JSONText, nullable=True)
    map_evidence_level: Mapped[str] = mapped_column(String(SHORT), default=EvidenceLevel.E0.value)

    sources: Mapped[list["Source"]] = relationship(back_populates="topic")
    concepts: Mapped[list["Concept"]] = relationship(back_populates="topic")


# --------------------------------------------------------------------------
# 证据图
# --------------------------------------------------------------------------


class Source(Base, TimestampMixin):
    """一份资料。content_hash 用于重复上传复用解析结果（文档 5.4）。"""

    __tablename__ = "source"
    __table_args__ = (Index("ix_source_topic", "topic_id"),)

    id: Mapped[str] = mapped_column(String(SHORT), primary_key=True, default=lambda: new_id("src"))
    topic_id: Mapped[str | None] = mapped_column(
        String(SHORT), ForeignKey("topic.id", ondelete="CASCADE"), nullable=True
    )
    title: Mapped[str] = mapped_column(String(LONG), default="")
    authors: Mapped[list | None] = mapped_column(JSONText, nullable=True)
    year: Mapped[int | None] = mapped_column(Integer, nullable=True)
    url: Mapped[str] = mapped_column(Text, default="")
    file_path: Mapped[str] = mapped_column(Text, default="")
    mime: Mapped[str] = mapped_column(String(SHORT), default="")
    full_text_status: Mapped[str] = mapped_column(
        String(SHORT), default="unknown"
    )  # full|abstract|unknown|failed
    content_hash: Mapped[str] = mapped_column(String(MID), default="", index=True)
    evidence_level: Mapped[str] = mapped_column(String(SHORT), default=EvidenceLevel.E1.value)
    parse_error: Mapped[str] = mapped_column(Text, default="")
    citation_count: Mapped[int] = mapped_column(Integer, default=0)

    topic: Mapped[Topic | None] = relationship(back_populates="sources")
    passages: Mapped[list["Passage"]] = relationship(back_populates="source")


class Passage(Base, TimestampMixin):
    """一个段落 —— 引用的最小粒度，引用校验就是拿 quote 做子串匹配。"""

    __tablename__ = "passage"
    __table_args__ = (Index("ix_passage_source", "source_id"),)

    id: Mapped[str] = mapped_column(String(SHORT), primary_key=True, default=lambda: new_id("psg"))
    source_id: Mapped[str] = mapped_column(
        String(SHORT), ForeignKey("source.id", ondelete="CASCADE"), nullable=False
    )
    locator: Mapped[str] = mapped_column(String(MID), default="")  # p.12 / §3.2 / chunk 7
    text: Mapped[str] = mapped_column(Text, default="")
    tokens: Mapped[int] = mapped_column(Integer, default=0)
    # embedding 留空：v1 只做 BM25，向量后续接 sqlite-vec / pgvector
    embedding: Mapped[list | None] = mapped_column(JSONText, nullable=True)

    source: Mapped[Source] = relationship(back_populates="passages")


class Evidence(Base, TimestampMixin):
    """claim ↔ passage 的一条支撑 / 反驳关系。"""

    __tablename__ = "evidence"
    __table_args__ = (Index("ix_evidence_claim", "claim_id"),)

    id: Mapped[str] = mapped_column(String(SHORT), primary_key=True, default=lambda: new_id("evd"))
    claim_id: Mapped[str] = mapped_column(
        String(SHORT), ForeignKey("claim.id", ondelete="CASCADE"), nullable=False
    )
    passage_id: Mapped[str | None] = mapped_column(String(SHORT), nullable=True)
    direction: Mapped[str] = mapped_column(String(SHORT), default="supports")  # supports|contradicts
    strength: Mapped[float] = mapped_column(Float, default=1.0)
    quote: Mapped[str] = mapped_column(Text, default="")
    # 校验结果：pass|mismatch|missing_passage
    verify_status: Mapped[str] = mapped_column(String(SHORT), default="unverified")
    verify_note: Mapped[str] = mapped_column(Text, default="")


# --------------------------------------------------------------------------
# 知识图
# --------------------------------------------------------------------------


class Concept(Base, TimestampMixin):
    """概念节点。content_type 决定学习方法，goal_relevance 决定要不要诊断。"""

    __tablename__ = "concept"
    __table_args__ = (Index("ix_concept_topic", "topic_id"),)

    id: Mapped[str] = mapped_column(String(SHORT), primary_key=True, default=lambda: new_id("cpt"))
    topic_id: Mapped[str | None] = mapped_column(
        String(SHORT), ForeignKey("topic.id", ondelete="CASCADE"), nullable=True
    )
    name: Mapped[str] = mapped_column(String(MID), nullable=False)
    aliases: Mapped[list | None] = mapped_column(JSONText, nullable=True)
    one_line: Mapped[str] = mapped_column(Text, default="")
    why_it_matters: Mapped[str] = mapped_column(Text, default="")
    layer: Mapped[int] = mapped_column(Integer, default=0)
    content_type: Mapped[str] = mapped_column(String(SHORT), default=ContentType.FACT.value)
    centrality: Mapped[float] = mapped_column(Float, default=0.5)
    goal_relevance: Mapped[str] = mapped_column(String(SHORT), default=GoalRelevance.MUST.value)
    prerequisites: Mapped[list | None] = mapped_column(JSONText, nullable=True)
    verification_question: Mapped[str] = mapped_column(Text, default="")
    verification_type: Mapped[str] = mapped_column(String(SHORT), default=QuestionType.OPEN.value)
    # 从术语图谱「加入学习舱」时记录来源，便于回溯与按图谱幂等去重
    source_chain_id: Mapped[str | None] = mapped_column(String(SHORT), nullable=True)

    topic: Mapped[Topic | None] = relationship(back_populates="concepts")


class ConceptEdge(Base, TimestampMixin):
    __tablename__ = "concept_edge"
    __table_args__ = (
        UniqueConstraint("from_id", "to_id", "type", name="uq_concept_edge"),
    )

    id: Mapped[str] = mapped_column(String(SHORT), primary_key=True, default=lambda: new_id("ced"))
    from_id: Mapped[str] = mapped_column(String(SHORT), nullable=False)
    to_id: Mapped[str] = mapped_column(String(SHORT), nullable=False)
    type: Mapped[str] = mapped_column(
        String(SHORT), default="prerequisite"
    )  # prerequisite|part_of|contrasts_with


class Route(Base, TimestampMixin):
    """一条技术路线。routes 是 60 秒地图的主干。"""

    __tablename__ = "route"

    id: Mapped[str] = mapped_column(String(SHORT), primary_key=True, default=lambda: new_id("rte"))
    topic_id: Mapped[str | None] = mapped_column(String(SHORT), nullable=True)
    name: Mapped[str] = mapped_column(String(MID), default="")
    core_claim: Mapped[str] = mapped_column(Text, default="")
    representative_works: Mapped[list | None] = mapped_column(JSONText, nullable=True)
    evidence_ids: Mapped[list | None] = mapped_column(JSONText, nullable=True)
    weakness: Mapped[str] = mapped_column(Text, default="")


class Claim(Base, TimestampMixin):
    """一条可追溯的结论。改结论不覆盖，靠 correction 挂新结论。"""

    __tablename__ = "claim"
    __table_args__ = (Index("ix_claim_topic", "topic_id"),)

    id: Mapped[str] = mapped_column(String(SHORT), primary_key=True, default=lambda: new_id("clm"))
    topic_id: Mapped[str | None] = mapped_column(String(SHORT), nullable=True)
    text: Mapped[str] = mapped_column(Text, default="")
    type: Mapped[str] = mapped_column(String(SHORT), default=ClaimType.FACT.value)
    annotation: Mapped[str] = mapped_column(String(SHORT), default=Annotation.INFERRED.value)
    confidence: Mapped[float] = mapped_column(Float, default=0.5)
    status: Mapped[str] = mapped_column(String(SHORT), default=ClaimStatus.UNSUPPORTED.value)
    concept_ids: Mapped[list | None] = mapped_column(JSONText, nullable=True)
    conditions: Mapped[str] = mapped_column(Text, default="")
    caveats: Mapped[str] = mapped_column(Text, default="")
    source_ids: Mapped[list | None] = mapped_column(JSONText, nullable=True)
    superseded_by: Mapped[str | None] = mapped_column(String(SHORT), nullable=True)

    evidences: Mapped[list[Evidence]] = relationship(
        back_populates=None, cascade="all, delete-orphan"
    )


# --------------------------------------------------------------------------
# 学习者图
# --------------------------------------------------------------------------


class LearnerProfile(Base, TimestampMixin):
    __tablename__ = "learner_profile"

    id: Mapped[str] = mapped_column(String(SHORT), primary_key=True, default=lambda: new_id("lpf"))
    user_id: Mapped[str] = mapped_column(String(SHORT), default="")
    topic_id: Mapped[str | None] = mapped_column(String(SHORT), nullable=True)
    goal_type: Mapped[str] = mapped_column(String(SHORT), default="")
    background: Mapped[str] = mapped_column(Text, default="")
    time_budget: Mapped[int] = mapped_column(Integer, default=30)  # 每天分钟数
    depth_preference: Mapped[str] = mapped_column(String(SHORT), default="balanced")
    analogy_domains: Mapped[list | None] = mapped_column(JSONText, nullable=True)
    constraints: Mapped[str] = mapped_column(Text, default="")


class LearnerConcept(Base, TimestampMixin):
    """用户对某个概念的掌握状态。掌握度与信心分开记，才谈得上校准。"""

    __tablename__ = "learner_concept"
    __table_args__ = (
        UniqueConstraint("user_id", "concept_id", name="uq_learner_concept"),
        Index("ix_lc_next_review", "next_review"),
    )

    id: Mapped[str] = mapped_column(String(SHORT), primary_key=True, default=lambda: new_id("lcp"))
    user_id: Mapped[str] = mapped_column(String(SHORT), default="")
    concept_id: Mapped[str] = mapped_column(String(SHORT), nullable=False)
    self_state: Mapped[int | None] = mapped_column(Integer, nullable=True)  # 0-3 自报
    verified: Mapped[int] = mapped_column(Integer, default=0)
    mastery: Mapped[float] = mapped_column(Float, default=0.0)
    confidence: Mapped[float] = mapped_column(Float, default=0.0)
    calibration: Mapped[float] = mapped_column(Float, default=0.0)
    source: Mapped[str] = mapped_column(String(SHORT), default="self_report")
    last_review: Mapped[datetime.datetime | None] = mapped_column(DateTime, nullable=True)
    next_review: Mapped[datetime.datetime | None] = mapped_column(DateTime, nullable=True)
    interval_days: Mapped[float] = mapped_column(Float, default=1.0)
    ease: Mapped[float] = mapped_column(Float, default=2.3)  # SM-2 简化版
    lapses: Mapped[int] = mapped_column(Integer, default=0)
    seen_types: Mapped[list | None] = mapped_column(JSONText, nullable=True)


class Misconception(Base, TimestampMixin):
    __tablename__ = "misconception"

    id: Mapped[str] = mapped_column(String(SHORT), primary_key=True, default=lambda: new_id("msc"))
    user_id: Mapped[str] = mapped_column(String(SHORT), default="")
    concept_id: Mapped[str | None] = mapped_column(String(SHORT), nullable=True)
    statement: Mapped[str] = mapped_column(Text, default="")
    correction: Mapped[str] = mapped_column(Text, default="")
    evidence: Mapped[str] = mapped_column(Text, default="")
    status: Mapped[str] = mapped_column(String(SHORT), default="active")  # active|resolved
    detected_by: Mapped[str] = mapped_column(String(SHORT), default="quiz")


# --------------------------------------------------------------------------
# 问题链
# --------------------------------------------------------------------------


class Question(Base, TimestampMixin):
    __tablename__ = "question"
    __table_args__ = (Index("ix_question_topic", "topic_id"),)

    id: Mapped[str] = mapped_column(String(SHORT), primary_key=True, default=lambda: new_id("qst"))
    topic_id: Mapped[str | None] = mapped_column(String(SHORT), nullable=True)
    context: Mapped[str] = mapped_column(String(SHORT), default=QuestionContext.PRACTICE.value)
    type: Mapped[str] = mapped_column(String(SHORT), default=QuestionType.MCQ.value)
    stem: Mapped[str] = mapped_column(Text, default="")
    options: Mapped[list | None] = mapped_column(JSONText, nullable=True)
    answer_key: Mapped[str] = mapped_column(Text, default="")
    concept_ids: Mapped[list | None] = mapped_column(JSONText, nullable=True)
    claim_ids: Mapped[list | None] = mapped_column(JSONText, nullable=True)
    citations: Mapped[list | None] = mapped_column(JSONText, nullable=True)
    misconception_targets: Mapped[list | None] = mapped_column(JSONText, nullable=True)
    difficulty: Mapped[float] = mapped_column(Float, default=0.5)
    bloom: Mapped[str] = mapped_column(String(SHORT), default="understand")
    variant_of: Mapped[str | None] = mapped_column(String(SHORT), nullable=True)
    status: Mapped[str] = mapped_column(String(SHORT), default="active")


class Rubric(Base, TimestampMixin):
    __tablename__ = "rubric"

    id: Mapped[str] = mapped_column(String(SHORT), primary_key=True, default=lambda: new_id("rbr"))
    question_id: Mapped[str | None] = mapped_column(String(SHORT), nullable=True)
    mode: Mapped[str] = mapped_column(
        String(SHORT), default="checklist"
    )  # deterministic|checklist|dimensional
    pass_threshold: Mapped[float] = mapped_column(Float, default=0.6)
    notes: Mapped[str] = mapped_column(Text, default="")

    criteria: Mapped[list["RubricCriterion"]] = relationship(
        cascade="all, delete-orphan", back_populates="rubric"
    )


class RubricCriterion(Base, TimestampMixin):
    __tablename__ = "rubric_criterion"

    id: Mapped[str] = mapped_column(String(SHORT), primary_key=True, default=lambda: new_id("rbc"))
    rubric_id: Mapped[str] = mapped_column(
        String(SHORT), ForeignKey("rubric.id", ondelete="CASCADE"), nullable=False
    )
    text: Mapped[str] = mapped_column(Text, default="")
    weight: Mapped[float] = mapped_column(Float, default=1.0)
    required: Mapped[int] = mapped_column(Integer, default=0)
    evidence_hint: Mapped[str] = mapped_column(Text, default="")
    order: Mapped[int] = mapped_column(Integer, default=0)

    rubric: Mapped[Rubric] = relationship(back_populates="criteria")


class Attempt(Base, TimestampMixin):
    """一次作答。matched / missed / wrong 三段反馈直接落库（文档 6.4）。"""

    __tablename__ = "attempt"
    __table_args__ = (Index("ix_attempt_question", "question_id"),)

    id: Mapped[str] = mapped_column(String(SHORT), primary_key=True, default=lambda: new_id("atp"))
    question_id: Mapped[str | None] = mapped_column(String(SHORT), nullable=True)
    user_id: Mapped[str] = mapped_column(String(SHORT), default="")
    answer: Mapped[str] = mapped_column(Text, default="")
    normalized_answer: Mapped[str] = mapped_column(Text, default="")
    confidence: Mapped[float] = mapped_column(Float, default=0.5)
    hints_used: Mapped[int] = mapped_column(Integer, default=0)
    time_spent: Mapped[int] = mapped_column(Integer, default=0)
    score: Mapped[float] = mapped_column(Float, default=0.0)
    level: Mapped[int] = mapped_column(Integer, default=0)  # 0-3
    matched_criteria: Mapped[list | None] = mapped_column(JSONText, nullable=True)
    missed_criteria: Mapped[list | None] = mapped_column(JSONText, nullable=True)
    wrong_criteria: Mapped[list | None] = mapped_column(JSONText, nullable=True)
    detected_misconceptions: Mapped[list | None] = mapped_column(JSONText, nullable=True)
    feedback: Mapped[str] = mapped_column(Text, default="")
    graded_by: Mapped[str] = mapped_column(String(SHORT), default="examiner")
    critic_status: Mapped[str] = mapped_column(String(SHORT), default="pending")


class ReviewItem(Base, TimestampMixin):
    """间隔复习队列。SM-2 简化版（文档 6.6）。"""

    __tablename__ = "review_item"
    __table_args__ = (Index("ix_review_due", "due_at"),)

    id: Mapped[str] = mapped_column(String(SHORT), primary_key=True, default=lambda: new_id("rvi"))
    user_id: Mapped[str] = mapped_column(String(SHORT), default="")
    concept_id: Mapped[str] = mapped_column(String(SHORT), nullable=False)
    question_id: Mapped[str | None] = mapped_column(String(SHORT), nullable=True)
    due_at: Mapped[datetime.datetime] = mapped_column(DateTime, default=utcnow)
    interval_days: Mapped[float] = mapped_column(Float, default=1.0)
    ease: Mapped[float] = mapped_column(Float, default=2.3)
    lapses: Mapped[int] = mapped_column(Integer, default=0)
    last_score: Mapped[float] = mapped_column(Float, default=0.0)
    last_type: Mapped[str] = mapped_column(String(SHORT), default="")
    state: Mapped[str] = mapped_column(String(SHORT), default="active")  # active|suspended|graduated


# --------------------------------------------------------------------------
# 产物与更正
# --------------------------------------------------------------------------


class Artifact(Base, TimestampMixin):
    __tablename__ = "artifact"

    id: Mapped[str] = mapped_column(String(SHORT), primary_key=True, default=lambda: new_id("art"))
    topic_id: Mapped[str | None] = mapped_column(String(SHORT), nullable=True)
    type: Mapped[str] = mapped_column(String(SHORT), default="report")  # report|survey|checkup
    version: Mapped[int] = mapped_column(Integer, default=1)
    title: Mapped[str] = mapped_column(String(MID), default="")
    sections: Mapped[list | None] = mapped_column(JSONText, nullable=True)
    source_snapshot: Mapped[dict | None] = mapped_column(JSONText, nullable=True)


class Correction(Base, TimestampMixin):
    """更正账本：旧结论不覆盖，新结论挂上去（文档 5.5）。"""

    __tablename__ = "correction"

    id: Mapped[str] = mapped_column(String(SHORT), primary_key=True, default=lambda: new_id("crt"))
    old_claim_id: Mapped[str] = mapped_column(String(SHORT), default="")
    new_claim_id: Mapped[str] = mapped_column(String(SHORT), default="")
    reason: Mapped[str] = mapped_column(Text, default="")
    scope: Mapped[str] = mapped_column(String(SHORT), default="")


# --------------------------------------------------------------------------
# 引擎
# --------------------------------------------------------------------------


class WorkItem(Base, TimestampMixin):
    """CAS 抢占的工作队列。状态在 DB 不在内存 —— 多进程和重启恢复天然可用。"""

    __tablename__ = "work_item"
    __table_args__ = (
        Index("ix_work_state_kind", "state", "kind"),
        Index("ix_work_item_user", "user_id"),
    )

    id: Mapped[str] = mapped_column(String(SHORT), primary_key=True, default=lambda: new_id("wrk"))
    topic_id: Mapped[str | None] = mapped_column(String(SHORT), nullable=True)
    # 发起人：队列是全体账号共用的，/api/jobs 靠它只回自己的任务。
    # 老库没有这一列（迁移时补成 NULL），历史任务按主题归属兜底。
    user_id: Mapped[str | None] = mapped_column(String(SHORT), nullable=True)
    kind: Mapped[str] = mapped_column(String(SHORT), default="extract")  # parse|extract|map|...
    payload: Mapped[dict | None] = mapped_column(JSONText, nullable=True)
    state: Mapped[str] = mapped_column(String(SHORT), default=WorkState.OPEN.value, index=True)
    worker: Mapped[str] = mapped_column(String(SHORT), default="")
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    last_error: Mapped[str] = mapped_column(Text, default="")
    # 进度：{"done": 3, "total": 12, "note": "正在给 梯度下降 出题"}
    # 造题库这类一次跑十几分钟的任务，没有进度用户会以为卡死。
    progress_json: Mapped[dict | None] = mapped_column(JSONText, nullable=True)


class Event(Base, TimestampMixin):
    """过程记录 + 事件水位线。SSE 从这张表补历史。"""

    __tablename__ = "event"
    __table_args__ = (Index("ix_event_topic_seq", "topic_id", "seq"),)

    # seq 单独做自增主键（复合主键在 SQLite 上不触发 autoincrement）
    seq: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    id: Mapped[str] = mapped_column(String(SHORT), default=lambda: new_id("evt"), index=True)
    topic_id: Mapped[str | None] = mapped_column(String(SHORT), nullable=True)
    kind: Mapped[str] = mapped_column(String(SHORT), default="info", index=True)
    actor: Mapped[str] = mapped_column(String(SHORT), default="system")  # agent 名
    level: Mapped[str] = mapped_column(String(SHORT), default="info")  # info|warn|error
    message: Mapped[str] = mapped_column(Text, default="")
    payload: Mapped[dict | None] = mapped_column(JSONText, nullable=True)


# --------------------------------------------------------------------------
# 对话：会话 + 消息（此前对话完全无状态，刷新即丢）
# --------------------------------------------------------------------------


class Conversation(Base, TimestampMixin):
    """一个会话。消息体在 ChatMessage，按 conversation_id 取，按时间正序。"""

    __tablename__ = "conversation"
    __table_args__ = (Index("ix_conversation_updated", "updated_at"),)

    id: Mapped[str] = mapped_column(
        String(SHORT), primary_key=True, default=lambda: new_id("cnv")
    )
    title: Mapped[str] = mapped_column(String(MID), default="")
    topic_id: Mapped[str | None] = mapped_column(String(SHORT), nullable=True)
    mode: Mapped[str] = mapped_column(String(SHORT), default="deep")  # quick|deep|quiz
    message_count: Mapped[int] = mapped_column(Integer, default=0)
    last_message_at: Mapped[datetime.datetime | None] = mapped_column(DateTime, nullable=True)
    # 会话归属：没有它，任何登录账号都能看到/操作全库会话（历史库无此列，启动时幂等补上）
    user_id: Mapped[str | None] = mapped_column(String(SHORT), nullable=True)


class ChatMessage(Base, TimestampMixin):
    """一问一答各存一行。role=user 的是用户输入，assistant 的是模型回复。"""

    __tablename__ = "chat_message"
    __table_args__ = (Index("ix_chat_msg_conv", "conversation_id", "created_at"),)

    id: Mapped[str] = mapped_column(String(SHORT), primary_key=True, default=lambda: new_id("msg"))
    conversation_id: Mapped[str] = mapped_column(String(SHORT), index=True)
    role: Mapped[str] = mapped_column(String(SHORT), default="user")  # user|assistant
    content: Mapped[str] = mapped_column(Text, default="")
    mode: Mapped[str] = mapped_column(String(SHORT), default="")
    meta_json: Mapped[dict | None] = mapped_column(JSONText, nullable=True)


class InterviewSession(Base, TimestampMixin):
    """一场模拟面试的服务端会话（历史 + 状态）。

    以前整场面试只存在于浏览器 localStorage：切页、换设备、清缓存就没了，
    而正在生成的那一问断开后也无处可查，回来只能看到一句回答没人接。
    现在服务端是事实来源，页面只是视图：切走再回来照着 history 渲染即可。
    """

    __tablename__ = "interview_session"
    __table_args__ = (Index("ix_interview_user", "user_id", "updated_at"),)

    id: Mapped[str] = mapped_column(String(SHORT), primary_key=True, default=lambda: new_id("ivs"))
    user_id: Mapped[str] = mapped_column(String(SHORT), index=True)
    topic_id: Mapped[str | None] = mapped_column(String(SHORT), nullable=True)
    scene: Mapped[str] = mapped_column(String(MID), default="")
    difficulty: Mapped[str] = mapped_column(String(SHORT), default="")
    pressure: Mapped[str] = mapped_column(String(SHORT), default="")
    # [{"role": "user"|"assistant", "content": "..."}]
    history: Mapped[list | None] = mapped_column(JSONText, nullable=True)
    status: Mapped[str] = mapped_column(String(SHORT), default="active")  # active|ended


class StudyProgress(Base, TimestampMixin):
    """学习舱进度：当前讲到哪个术语、哪些已经讲过。

    此前只存在前端内存 + localStorage 里，切页面/刷新就归零 —— 表现是
    「学习舱每次都从头开始」。落库后进度跟着主题走，回来接着学。
    """

    __tablename__ = "study_progress"
    __table_args__ = (UniqueConstraint("user_id", "topic_id", name="uq_study_progress"),)

    id: Mapped[str] = mapped_column(String(SHORT), primary_key=True, default=lambda: new_id("stp"))
    user_id: Mapped[str] = mapped_column(String(SHORT), default="")
    topic_id: Mapped[str] = mapped_column(String(SHORT), nullable=False, index=True)
    cur_term: Mapped[str] = mapped_column(String(MID), default="")
    # 已讲过的术语名列表（按讲的顺序）
    done_terms: Mapped[list | None] = mapped_column(JSONText, nullable=True)
    conversation_id: Mapped[str | None] = mapped_column(String(SHORT), nullable=True)


class LLMUsage(Base, TimestampMixin):
    """模型调用账本。字符数只用来画趋势/估算体量，不做计费口径。"""

    __tablename__ = "llm_usage"
    __table_args__ = (Index("ix_llm_usage_created", "created_at"),)

    id: Mapped[str] = mapped_column(String(SHORT), primary_key=True, default=lambda: new_id("llm"))
    model: Mapped[str] = mapped_column(String(SHORT), default="")
    kind: Mapped[str] = mapped_column(String(SHORT), default="chat")  # 端点路径 / work/<kind>
    user_id: Mapped[str] = mapped_column(String(SHORT), default="", index=True)
    profile: Mapped[str] = mapped_column(String(32), default="")  # main / guest
    reasoning_effort: Mapped[str] = mapped_column(String(32), default="")
    latency_ms: Mapped[int] = mapped_column(Integer, default=0)
    prompt_chars: Mapped[int] = mapped_column(Integer, default=0)
    reply_chars: Mapped[int] = mapped_column(Integer, default=0)
    ok: Mapped[int] = mapped_column(Integer, default=1)
    conversation_id: Mapped[str | None] = mapped_column(String(SHORT), nullable=True)


class TermChain(Base, TimestampMixin):
    """术语知识谱系：种子术语 + 参数 + 有向图（nodes/edges）。

    与学习地图（Concept/Topic）解耦，是纯术语挖掘产物，不污染学习路径数据。
    graph_json: {"nodes":[{"id","name","one_line","side"}], "edges":[{"from","to","type"}]}
    side ∈ center|backward|forward；edge.type ∈ prereq|leads_to
    """

    __tablename__ = "term_chain"
    __table_args__ = (Index("ix_term_chain_user", "user_id"),)

    id: Mapped[str] = mapped_column(String(SHORT), primary_key=True, default=lambda: new_id("trm"))
    user_id: Mapped[str] = mapped_column(String(SHORT), default="", nullable=False)
    seed: Mapped[str] = mapped_column(String(MID), default="", nullable=False)
    params_json: Mapped[dict | None] = mapped_column(JSONText, nullable=True)
    graph_json: Mapped[dict | None] = mapped_column(JSONText, nullable=True)
    status: Mapped[str] = mapped_column(String(SHORT), default="pending")  # pending|running|done|failed
    error: Mapped[str] = mapped_column(Text, default="")
    # 已加入的学习专题（图谱页可回跳；同一张图谱重复加入时复用）
    adopted_topic_id: Mapped[str | None] = mapped_column(String(SHORT), nullable=True)


class Setting(Base, TimestampMixin):
    """简单键值表：目前只放鉴权配置（auth.username / auth.password_hash）。

    「仅首次可设」的并发安全落在主键约束上，不靠上层 if 判断 —— 与 ARTEX 一致：
    bcrypt 加密要跑几十毫秒，两个并发请求之间有足够窗口让「先读再写」的读检查失效。
    """

    __tablename__ = "setting"

    key: Mapped[str] = mapped_column(String(MID), primary_key=True)
    value: Mapped[str] = mapped_column(Text, default="")
