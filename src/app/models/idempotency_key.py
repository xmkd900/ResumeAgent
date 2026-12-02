from datetime import datetime

from sqlalchemy import JSON, DateTime, ForeignKey, Index, Integer, String, UniqueConstraint, func
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base


class IdempotencyKey(Base):
    """回答提交的幂等键。

    语义：同一用户 + 同一 `Idempotency-Key`，只有第一次请求真正执行；
    重复请求返回首次结果（包括流式请求，直接回放存下来的 result 事件）。

    为什么落 MySQL 而不是只用 Redis：
    - 重复提交最常见的原因是"用户看到卡住就再点一次"，跨分钟甚至跨刷新，
      Redis 过期或重启后去重就失效了；而重复判卷会重复扣费；
    - 这张表本身也是"重复提交率/幂等命中率"的数据源。

    状态只有 in_progress → done；失败会删行，允许用户换 key 或原 key 重试。
    """

    __tablename__ = "idempotency_key"
    __table_args__ = (
        UniqueConstraint("user_id", "key_value", name="uk_idem_user_key"),
        Index("ix_idem_created", "created_at"),
        {"comment": "幂等键：同一用户同一 key 只执行一次，重复请求回放首次结果"},
    )

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(
        ForeignKey("user.id", ondelete="CASCADE"), comment="所属用户"
    )
    key_value: Mapped[str] = mapped_column(
        String(128), comment="请求头 Idempotency-Key 的值"
    )
    endpoint: Mapped[str] = mapped_column(
        String(64), default="", comment="接口标识，如 answer / answer_stream"
    )
    request_hash: Mapped[str] = mapped_column(
        String(64), default="", comment="请求体指纹：同 key 不同体应拒绝，避免误回放"
    )
    status: Mapped[str] = mapped_column(
        String(16), default="in_progress", comment="in_progress / done"
    )
    response: Mapped[dict | None] = mapped_column(
        JSON, comment="首次执行的最终结果（result 事件数据）"
    )
    status_code: Mapped[int] = mapped_column(Integer, default=200, comment="首次执行的 HTTP 状态")
    created_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), comment="首次请求时间"
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime,
        server_default=func.now(),
        onupdate=func.now(),
        comment="最近一次状态变更时间",
    )
