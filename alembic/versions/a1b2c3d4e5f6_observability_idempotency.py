"""observability + idempotency + session optimistic lock

三件事一起做，因为它们都是"把 agent 从能跑推进到能上线"的同一层工作：
1. llm_call_log：每次模型调用记场景/token/成本/延迟，供报表与预算熔断；
2. idempotency_key：回答提交去重，避免重复判卷重复扣费；
3. interview_session.version：乐观锁，防止旧标签页覆盖新状态。

Revision ID: a1b2c3d4e5f6
Revises: e5f6a7b8c9d0
Create Date: 2026-11-29 18:30:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "a1b2c3d4e5f6"
down_revision: str | Sequence[str] | None = "e5f6a7b8c9d0"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "llm_call_log",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=True, comment="调用者用户 ID（匿名/后台任务为空）"),
        sa.Column(
            "session_id",
            sa.Integer(),
            nullable=True,
            comment="面试会话 ID（用于按场聚合成本；非面试场景为空）",
        ),
        sa.Column(
            "scene",
            sa.String(length=32),
            nullable=False,
            comment="场景：judge/director/briefing/diagnosis/growth/claims",
        ),
        sa.Column("model", sa.String(length=64), nullable=False, comment="实际调用的模型名"),
        sa.Column("prompt_tokens", sa.Integer(), nullable=False, comment="输入 token"),
        sa.Column("completion_tokens", sa.Integer(), nullable=False, comment="输出 token"),
        sa.Column(
            "cost_yuan",
            sa.Numeric(precision=14, scale=6),
            nullable=False,
            comment="按配置单价估算的成本（元）",
        ),
        sa.Column("latency_ms", sa.Integer(), nullable=False, comment="端到端耗时（毫秒）"),
        sa.Column("status", sa.String(length=16), nullable=False, comment="ok / error / cache_hit"),
        sa.Column(
            "cache_hit",
            sa.Boolean(),
            nullable=False,
            comment="是否由精确缓存命中（命中不计成本）",
        ),
        sa.Column(
            "error_kind",
            sa.String(length=32),
            nullable=True,
            comment="失败分类：timeout / auth / rate_limit / bad_request / other",
        ),
        sa.Column(
            "created_at",
            sa.DateTime(),
            server_default=sa.text("now()"),
            nullable=False,
            comment="调用发生时间",
        ),
        sa.ForeignKeyConstraint(["user_id"], ["user.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
        comment="LLM 调用观测：场景 / token / 成本 / 延迟 / 缓存命中",
    )
    op.create_index("ix_llm_log_scene_created", "llm_call_log", ["scene", "created_at"])
    op.create_index("ix_llm_log_user_created", "llm_call_log", ["user_id", "created_at"])
    op.create_index("ix_llm_log_session", "llm_call_log", ["session_id"])

    op.create_table(
        "idempotency_key",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False, comment="所属用户"),
        sa.Column(
            "key_value",
            sa.String(length=128),
            nullable=False,
            comment="请求头 Idempotency-Key 的值",
        ),
        sa.Column(
            "endpoint",
            sa.String(length=64),
            nullable=False,
            comment="接口标识，如 answer / answer_stream",
        ),
        sa.Column(
            "request_hash",
            sa.String(length=64),
            nullable=False,
            comment="请求体指纹：同 key 不同体应拒绝，避免误回放",
        ),
        sa.Column("status", sa.String(length=16), nullable=False, comment="in_progress / done"),
        sa.Column(
            "response",
            sa.JSON(),
            nullable=True,
            comment="首次执行的最终结果（result 事件数据）",
        ),
        sa.Column("status_code", sa.Integer(), nullable=False, comment="首次执行的 HTTP 状态"),
        sa.Column(
            "created_at",
            sa.DateTime(),
            server_default=sa.text("now()"),
            nullable=False,
            comment="首次请求时间",
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(),
            server_default=sa.text("now()"),
            nullable=False,
            comment="最近一次状态变更时间",
        ),
        sa.ForeignKeyConstraint(["user_id"], ["user.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("user_id", "key_value", name="uk_idem_user_key"),
        comment="幂等键：同一用户同一 key 只执行一次，重复请求回放首次结果",
    )
    op.create_index("ix_idem_created", "idempotency_key", ["created_at"])

    op.add_column(
        "interview_session",
        sa.Column(
            "version",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("1"),
            comment="乐观锁版本号：每次更新自增，提交时版本不符即冲突",
        ),
    )


def downgrade() -> None:
    op.drop_column("interview_session", "version")
    # 直接删表：索引与外键随表一起消失。逐条 drop_index 会撞上
    # "index needed in a foreign key constraint"（user_id 的外键复用了索引）。
    op.drop_table("idempotency_key")
    op.drop_table("llm_call_log")
