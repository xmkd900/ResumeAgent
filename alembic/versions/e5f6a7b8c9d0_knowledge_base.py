"""knowledge base: kb_document + kb_chunk

知识库与题库分表：题库是考题（判卷依据），知识库是讲解材料（不参与打分）。

Revision ID: e5f6a7b8c9d0
Revises: c9d0e1f2a3b4
Create Date: 2026-11-26 15:10:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "e5f6a7b8c9d0"
down_revision: str | Sequence[str] | None = "c9d0e1f2a3b4"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "kb_document",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False, comment="文档 ID"),
        sa.Column("title", sa.String(length=128), nullable=False, comment="专题名，如「MySQL 索引与查询优化」"),
        sa.Column("source", sa.String(length=128), nullable=False, comment="出处名称，如「MySQL 8.0 Reference Manual」"),
        sa.Column("source_url", sa.String(length=512), nullable=True, comment="出处链接，便于读者核对原始文档"),
        sa.Column("version", sa.String(length=32), nullable=False, comment="内容版本；改动后重建索引"),
        sa.Column("chunk_count", sa.Integer(), nullable=False, comment="下属条目数（导入时回填）"),
        sa.Column("status", sa.String(length=16), nullable=False, comment="状态：draft 草稿 / published 已发布"),
        sa.Column("created_at", sa.DateTime(), server_default=sa.text("now()"), nullable=False, comment="创建时间"),
        sa.PrimaryKeyConstraint("id"),
        comment="知识库文档：一个技术专题，下挂若干问答条目",
    )
    op.create_table(
        "kb_chunk",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False, comment="条目 ID"),
        sa.Column("document_id", sa.Integer(), nullable=False, comment="所属文档 ID"),
        sa.Column("chunk_index", sa.Integer(), nullable=False, comment="文档内顺序，从 1 开始"),
        sa.Column("question", sa.Text(), nullable=False, comment="条目的检索入口：一个具体问题"),
        sa.Column("answer", sa.Text(), nullable=False, comment="讲解正文：机制、边界代价、常见误区"),
        sa.Column("tags", sa.JSON(), nullable=True, comment='标签，用于与薄弱点关联，如 ["索引","最左前缀"]'),
        sa.Column("vector_id", sa.String(length=64), nullable=True, comment="Qdrant point id（导入向量库时回填）"),
        sa.Column("enabled", sa.Boolean(), nullable=False, comment="是否参与检索：0 停用 / 1 启用"),
        sa.Column("created_at", sa.DateTime(), server_default=sa.text("now()"), nullable=False, comment="创建时间"),
        sa.ForeignKeyConstraint(["document_id"], ["kb_document.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("document_id", "chunk_index", name="uk_kb_chunk_order"),
        comment="知识库条目：一条问答，供检索与讲解引用",
    )
    op.create_index("ix_kb_chunk_enabled", "kb_chunk", ["enabled"], unique=False)


def downgrade() -> None:
    op.drop_index("ix_kb_chunk_enabled", table_name="kb_chunk")
    op.drop_table("kb_chunk")
    op.drop_table("kb_document")
