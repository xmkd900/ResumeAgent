from datetime import datetime
from decimal import Decimal

from sqlalchemy import (
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base


class LlmCallLog(Base):
    """一次模型调用的观测记录。

    只记"花了多少、慢在哪、失败了没有"，不记 prompt 与回答正文：
    - 正文可能含简历与回答（PII），落库会扩大暴露面；
    - 成本与延迟报表只需要计数与耗时，排查 prompt 用 LangSmith 或日志。

    写入走独立 Session（见 `app.observability.llm_log`），不参与业务事务：
    业务回滚不应该抹掉"这次调用已经花钱了"的事实。
    """

    __tablename__ = "llm_call_log"
    __table_args__ = (
        Index("ix_llm_log_scene_created", "scene", "created_at"),
        Index("ix_llm_log_user_created", "user_id", "created_at"),
        Index("ix_llm_log_session", "session_id"),
        {"comment": "LLM 调用观测：场景 / token / 成本 / 延迟 / 缓存命中"},
    )

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    user_id: Mapped[int | None] = mapped_column(
        ForeignKey("user.id", ondelete="SET NULL"),
        comment="调用者用户 ID（匿名/后台任务为空）",
    )
    session_id: Mapped[int | None] = mapped_column(
        Integer, comment="面试会话 ID（用于按场聚合成本；非面试场景为空）"
    )
    scene: Mapped[str] = mapped_column(
        String(32), default="unknown", comment="场景：judge/director/briefing/diagnosis/growth/claims"
    )
    model: Mapped[str] = mapped_column(String(64), default="", comment="实际调用的模型名")
    prompt_tokens: Mapped[int] = mapped_column(Integer, default=0, comment="输入 token")
    completion_tokens: Mapped[int] = mapped_column(Integer, default=0, comment="输出 token")
    cost_yuan: Mapped[Decimal] = mapped_column(
        Numeric(14, 6), default=Decimal(0), comment="按配置单价估算的成本（元）"
    )
    latency_ms: Mapped[int] = mapped_column(Integer, default=0, comment="端到端耗时（毫秒）")
    status: Mapped[str] = mapped_column(
        String(16), default="ok", comment="ok / error / cache_hit"
    )
    cache_hit: Mapped[bool] = mapped_column(
        Boolean, default=False, comment="是否由精确缓存命中（命中不计成本）"
    )
    error_kind: Mapped[str | None] = mapped_column(
        String(32), comment="失败分类：timeout / auth / rate_limit / bad_request / other"
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), comment="调用发生时间"
    )
