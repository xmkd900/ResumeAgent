"""Qdrant 题库向量索引。

设计约束（与 ARCHITECTURE.md 一致）：
- **MySQL 是唯一事实源**，这里只是可丢弃的派生索引；召回后一律按 ID 回 MySQL；
- payload 只存过滤/展示需要的字段，不存题干全文与 rubric；
- 索引缺失、Qdrant 挂掉、模型不可用时，调用方必须能无感降级到 BM25。

collection 命名与维度见 `settings.QDRANT_COLLECTION` / `EMBEDDING_DIM`。
"""

from __future__ import annotations

import logging
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.models import InterviewQuestion
from app.services import embedding

logger = logging.getLogger(__name__)

_client: Any = None


class VectorStoreError(Exception):
    """Qdrant 不可用或索引操作失败。"""


def get_client() -> Any | None:
    """返回缓存的 Qdrant 客户端；连不上返回 None（调用方降级）。"""
    global _client
    if _client is not None:
        return _client
    try:
        from qdrant_client import QdrantClient

        # 跳过版本检查：客户端与服务端 minor 差可能超过 1，但用到的
        # `/points/query`（1.10+）与 upsert 在 1.15 服务端上已验证可用
        client = QdrantClient(
            url=settings.QDRANT_URL, timeout=5, check_compatibility=False
        )
        client.get_collections()  # 探活
        _client = client
        return _client
    except Exception as exc:  # noqa: BLE001  连不上就降级，不阻塞检索
        logger.info("Qdrant 不可用，向量检索降级：%s", exc)
        return None


def _collection_exists(client: Any, name: str | None = None) -> bool:
    """用列表接口判断存在性。

    不用 `client.collection_exists()`：它依赖 `/collections/{name}/exists`，
    Qdrant < 1.8 没有这个端点（本项目曾遇到 1.7.4 直接 404）。
    """
    target = name or settings.QDRANT_COLLECTION
    try:
        return target in {item.name for item in client.get_collections().collections}
    except Exception:  # noqa: BLE001
        return False


def ensure_collection(client: Any, name: str | None = None) -> None:
    """建 collection；已存在时校验维度，不一致就明确报错。

    维度校验必须在这里做：Qdrant 对维度不符的 upsert 只会返回 400，
    而换 embedding 模型（尤其从小模型换到 1024/1536 维云端模型）时，
    最容易被忽略的一步就是重建索引。
    """
    from qdrant_client.models import Distance, VectorParams

    target = name or settings.QDRANT_COLLECTION
    if _collection_exists(client, target):
        _assert_dimension(client, target)
        return
    client.create_collection(
        collection_name=target,
        vectors_config=VectorParams(
            size=settings.EMBEDDING_DIM, distance=Distance.COSINE
        ),
    )
    logger.info("已创建 Qdrant collection %s（%s 维）", target, settings.EMBEDDING_DIM)


def _assert_dimension(client: Any, name: str) -> None:
    try:
        info = client.get_collection(name)
        vectors = info.config.params.vectors
        size = vectors.size if hasattr(vectors, "size") else None
    except Exception:  # noqa: BLE001  拿不到就交给后续写入去暴露
        return
    if size and int(size) != settings.EMBEDDING_DIM:
        raise VectorStoreError(
            f"collection {name} 的向量维度是 {size}，与 EMBEDDING_DIM="
            f"{settings.EMBEDDING_DIM} 不一致。换 embedding 模型后必须重建索引："
            "uv run python scripts/index_questions.py --rebuild"
        )


def collection_ready(client: Any | None = None) -> bool:
    """索引是否可用（存在且非空）。"""
    client = client or get_client()
    if client is None:
        return False
    try:
        if not _collection_exists(client):
            return False
        return int(client.count(settings.QDRANT_COLLECTION).count) > 0
    except Exception:  # noqa: BLE001
        return False


def _payload(question: InterviewQuestion) -> dict:
    return {
        "question_id": question.id,
        "domain": question.domain,
        "competency": question.competency,
        "difficulty": question.difficulty,
        "question_type": question.question_type,
        "version": question.version,
    }


def index_questions(db: Session, *, rebuild: bool = True) -> dict:
    """把 published 题目全量写入 Qdrant（幂等：point id 即 question id）。"""
    client = get_client()
    if client is None:
        raise VectorStoreError(f"无法连接 Qdrant（{settings.QDRANT_URL}）")

    rows = list(
        db.scalars(
            select(InterviewQuestion)
            .where(InterviewQuestion.status == "published")
            .order_by(InterviewQuestion.id)
        ).all()
    )
    rows = [row for row in rows if (row.content or "").strip()]
    if not rows:
        raise VectorStoreError("题库为空，无法建立向量索引")

    name = settings.QDRANT_COLLECTION
    if rebuild and _collection_exists(client, name):
        client.delete_collection(name)
    ensure_collection(client)

    from qdrant_client.models import PointStruct

    vectors = embedding.embed_documents([row.content for row in rows])
    if len(vectors) != len(rows):
        raise VectorStoreError("向量数量与题目数量不一致")

    points = [
        PointStruct(id=row.id, vector=vector, payload=_payload(row))
        for row, vector in zip(rows, vectors)
    ]
    for start in range(0, len(points), 64):
        client.upsert(collection_name=name, points=points[start : start + 64])

    logger.info("已索引 %s 道题到 %s", len(points), name)
    return {"indexed": len(points), "collection": name}


def search_question_ids(
    query: str,
    *,
    domain: str,
    limit: int = 5,
    min_score: float | None = None,
) -> list[tuple[int, float]]:
    """按语义相似度召回 (question_id, score)。

    只做 domain 过滤（技术域 + common），其余结构化条件（competency/difficulty/
    exclude_ids）由调用方在内存里求交——避免把几百个 id 塞进 Qdrant 过滤器。
    """
    client = get_client()
    if client is None or not collection_ready(client):
        return []

    vector = embedding.embed_query(query)
    if not vector:
        return []

    from qdrant_client.models import FieldCondition, Filter, MatchAny

    domains = ["common"] if domain == "common" else [domain, "common"]
    floor = settings.VECTOR_MIN_SCORE if min_score is None else min_score
    try:
        response = client.query_points(
            collection_name=settings.QDRANT_COLLECTION,
            query=vector,
            limit=max(limit * 4, 20),
            query_filter=Filter(
                must=[FieldCondition(key="domain", match=MatchAny(any=domains))]
            ),
            with_payload=True,
        )
    except Exception as exc:  # noqa: BLE001  查询失败按无结果处理
        logger.info("Qdrant 查询失败，向量检索降级：%s", exc)
        return []

    hits: list[tuple[int, float]] = []
    for point in response.points:
        score = float(point.score or 0.0)
        if score < floor:
            continue
        payload = point.payload or {}
        question_id = payload.get("question_id")
        if isinstance(question_id, int):
            hits.append((question_id, score))
    hits.sort(key=lambda item: -item[1])
    return hits[:limit]
