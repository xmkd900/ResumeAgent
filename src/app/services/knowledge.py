"""知识库检索：按语义找到「讲这件事」的条目。

与题库检索的区别：
- 题库是短题干、术语密集，BM25F 为主（ADR-008/009）；
- 知识库是长文本讲解，用户用自然语言提问，向量为主、关键词兜底。

检索结果必须带出处（document.title / source / source_url），
因为讲解类内容一旦无法核对，就等于编造。
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.models import KbChunk, KbDocument
from app.services import embedding, vector_store

logger = logging.getLogger(__name__)


@dataclass(slots=True)
class KbHit:
    """一条检索命中，含出处。"""

    chunk_id: int
    question: str
    answer: str
    tags: list[str] = field(default_factory=list)
    document_title: str = ""
    source: str = ""
    source_url: str = ""
    score: float = 0.0


def _collection() -> str:
    return settings.QDRANT_KB_COLLECTION


def _index_text(chunk: KbChunk) -> str:
    """索引文本：问题在前，答案取前 300 字补充术语。"""
    answer = (chunk.answer or "").strip()
    return f"{chunk.question}\n{answer[:300]}"


def index_chunks(db: Session, *, rebuild: bool = True) -> dict:
    """把启用中的条目写入 Qdrant（point id = chunk_id）。"""
    client = vector_store.get_client()
    if client is None:
        raise vector_store.VectorStoreError(f"无法连接 Qdrant（{settings.QDRANT_URL}）")

    rows = list(
        db.scalars(
            select(KbChunk)
            .join(KbDocument, KbDocument.id == KbChunk.document_id)
            .where(KbChunk.enabled.is_(True), KbDocument.status == "published")
            .order_by(KbChunk.id)
        ).all()
    )
    if not rows:
        raise vector_store.VectorStoreError("知识库没有启用中的条目")

    name = _collection()
    if rebuild:
        try:
            if name in {item.name for item in client.get_collections().collections}:
                client.delete_collection(name)
        except Exception as exc:
            raise vector_store.VectorStoreError(
                f"删除旧 collection 失败：{exc}"
            ) from exc

    from qdrant_client.models import Distance, PointStruct, VectorParams

    if name not in {item.name for item in client.get_collections().collections}:
        client.create_collection(
            collection_name=name,
            vectors_config=VectorParams(
                size=settings.EMBEDDING_DIM, distance=Distance.COSINE
            ),
        )

    vectors = embedding.embed_documents([_index_text(row) for row in rows])
    points = [
        PointStruct(
            id=row.id,
            vector=vector,
            payload={"chunk_id": row.id, "document_id": row.document_id},
        )
        for row, vector in zip(rows, vectors)
    ]
    for start in range(0, len(points), 64):
        client.upsert(collection_name=name, points=points[start : start + 64])

    logger.info("已索引 %s 条知识库条目到 %s", len(points), name)
    return {"indexed": len(points), "collection": name}


def _hydrate(db: Session, chunk_ids: list[int], scores: dict[int, float]) -> list[KbHit]:
    if not chunk_ids:
        return []
    rows = db.execute(
        select(KbChunk, KbDocument)
        .join(KbDocument, KbDocument.id == KbChunk.document_id)
        .where(KbChunk.id.in_(chunk_ids), KbChunk.enabled.is_(True))
    ).all()
    by_id = {chunk.id: (chunk, document) for chunk, document in rows}

    hits: list[KbHit] = []
    for chunk_id in chunk_ids:
        pair = by_id.get(chunk_id)
        if pair is None:
            continue
        chunk, document = pair
        hits.append(
            KbHit(
                chunk_id=chunk.id,
                question=chunk.question,
                answer=chunk.answer,
                tags=[str(tag) for tag in (chunk.tags or [])],
                document_title=document.title,
                source=document.source,
                source_url=document.source_url or "",
                score=scores.get(chunk_id, 0.0),
            )
        )
    return hits


def _keyword_search(db: Session, query: str, limit: int) -> list[KbHit]:
    """向量不可用时的兜底：按问题/答案/标签做关键词匹配。

    这里不用 BM25，是因为知识库条数少且长文本，SQL 的 LIKE + 标签命中
    已经能覆盖大部分显式查询；真正难的口语化查询本就需要向量。
    """
    # 归一化后再匹配：中文技术词常带空格差异（"B+树" vs "B+ 树"），
    # 直接 LIKE 会漏掉本该命中的条目。
    tokens = [
        token.replace(" ", "")
        for token in re.split(r"[\s,，、]+", query)
        if len(token.replace(" ", "")) >= 2
    ]
    if not tokens:
        return []
    question_key = func.replace(KbChunk.question, " ", "")
    answer_key = func.replace(KbChunk.answer, " ", "")
    conditions = [
        or_(question_key.like(f"%{token}%"), answer_key.like(f"%{token}%"))
        for token in tokens
    ]
    rows = db.execute(
        select(KbChunk, KbDocument)
        .join(KbDocument, KbDocument.id == KbChunk.document_id)
        .where(KbChunk.enabled.is_(True), *conditions)
        .limit(limit)
    ).all()
    return [
        KbHit(
            chunk_id=chunk.id,
            question=chunk.question,
            answer=chunk.answer,
            tags=[str(tag) for tag in (chunk.tags or [])],
            document_title=document.title,
            source=document.source,
            source_url=document.source_url or "",
            score=0.0,
        )
        for chunk, document in rows
    ]


def search(
    db: Session,
    query: str,
    *,
    limit: int = 3,
    min_score: float | None = None,
) -> list[KbHit]:
    """按语义检索知识条目；任何异常都退化为关键词匹配。"""
    text = (query or "").strip()
    if not text:
        return []

    client = vector_store.get_client()
    if client is not None:
        try:
            if _collection() in {item.name for item in client.get_collections().collections}:
                vector = embedding.embed_query(text)
                if vector:
                    floor = settings.VECTOR_MIN_SCORE if min_score is None else min_score
                    response = client.query_points(
                        collection_name=_collection(),
                        query=vector,
                        limit=max(limit * 3, 10),
                        with_payload=True,
                    )
                    ids = [
                        int(point.id)
                        for point in response.points
                        if float(point.score or 0.0) >= floor
                    ]
                    scores = {
                        int(point.id): float(point.score or 0.0)
                        for point in response.points
                        if float(point.score or 0.0) >= floor
                    }
                    hits = _hydrate(db, ids[:limit], scores)
                    if hits:
                        return hits
        except Exception as exc:  # noqa: BLE001  检索失败不能阻塞讲解
            logger.info("知识库向量检索失败，退回关键词：%s", exc)

    return _keyword_search(db, text, limit)
