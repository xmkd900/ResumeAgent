"""知识库文档：一个专题（如「MySQL 索引与查询优化」）。

与题库的分工：
- 题库是**考题**（题干 + 期望要点 + rubric），用于出题和判卷；
- 知识库是**讲解材料**（问答条目 + 出处），用于练习讲解与答疑，不参与打分。

一条 document 对应一个技术专题，其下挂若干 chunk（问答条目）。
"""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import DateTime, Integer, String, func
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base

if TYPE_CHECKING:
    from app.models.kb_chunk import KbChunk


class KbDocument(Base):
    __tablename__ = "kb_document"
    __table_args__ = ({"comment": "知识库文档：一个技术专题，下挂若干问答条目"},)

    id: Mapped[int] = mapped_column(
        primary_key=True, autoincrement=True, comment="文档 ID"
    )
    title: Mapped[str] = mapped_column(
        String(128), comment="专题名，如「MySQL 索引与查询优化」"
    )
    source: Mapped[str] = mapped_column(
        String(128), comment="出处名称，如「MySQL 8.0 Reference Manual」"
    )
    source_url: Mapped[str | None] = mapped_column(
        String(512), comment="出处链接，便于读者核对原始文档"
    )
    version: Mapped[str] = mapped_column(
        String(32), default="v1", comment="内容版本；改动后重建索引"
    )
    chunk_count: Mapped[int] = mapped_column(
        Integer, default=0, comment="下属条目数（导入时回填）"
    )
    status: Mapped[str] = mapped_column(
        String(16), default="published", comment="状态：draft 草稿 / published 已发布"
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), comment="创建时间"
    )

    chunks: Mapped[list[KbChunk]] = relationship(
        back_populates="document", cascade="all, delete-orphan"
    )
