"""知识库条目：一条问答。

质量要求（写入种子时逐条检查）：
1. `answer` 必须包含「机制 / 边界代价 / 常见误区」三类信息，不能只给结论；
2. `source` 由所属 document 提供，正文事实必须能在原始文档里核对；
3. `tags` 用于和 `weak_point.related_tags` 关联，控制在 3-5 个；
4. **不用于判卷**——判卷标准只在题库的 `expected_points` / `rubric` 里。
"""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base

if TYPE_CHECKING:
    from app.models.kb_document import KbDocument


class KbChunk(Base):
    __tablename__ = "kb_chunk"
    __table_args__ = (
        UniqueConstraint("document_id", "chunk_index", name="uk_kb_chunk_order"),
        Index("ix_kb_chunk_enabled", "enabled"),
        {"comment": "知识库条目：一条问答，供检索与讲解引用"},
    )

    id: Mapped[int] = mapped_column(
        primary_key=True, autoincrement=True, comment="条目 ID"
    )
    document_id: Mapped[int] = mapped_column(
        ForeignKey("kb_document.id", ondelete="CASCADE"), comment="所属文档 ID"
    )
    chunk_index: Mapped[int] = mapped_column(
        Integer, comment="文档内顺序，从 1 开始"
    )
    question: Mapped[str] = mapped_column(
        Text, comment="条目的检索入口：一个具体问题"
    )
    answer: Mapped[str] = mapped_column(
        Text, comment="讲解正文：机制、边界代价、常见误区"
    )
    tags: Mapped[list | None] = mapped_column(
        JSON, comment="标签，用于与薄弱点关联，如 [\"索引\",\"最左前缀\"]"
    )
    vector_id: Mapped[str | None] = mapped_column(
        String(64), comment="Qdrant point id（导入向量库时回填）"
    )
    enabled: Mapped[bool] = mapped_column(
        Boolean, default=True, comment="是否参与检索：0 停用 / 1 启用"
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), comment="创建时间"
    )

    document: Mapped[KbDocument] = relationship(back_populates="chunks")
