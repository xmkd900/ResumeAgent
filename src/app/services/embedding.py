"""文本 → 向量：本地 ONNX 或云端 OpenAI 兼容端点。

职责边界：
- 只负责"文本 → 向量"，不做检索、不做缓存策略；
- 本地模型单例：首次调用约 10s 加载，之后常驻进程；
- **不在热路径自动加载**：调用方必须先确认要用向量检索，再触发；
- 云端失败一律抛 EmbeddingError，由调用方降级到 BM25（不返回零向量）。

为什么默认仍然用本地：
向量只做 BM25 无结果时的补位（ADR-009），调用量极小，本地模型零成本、无网络依赖。
云端适合"不想下载 400MB 模型 / 机器跑不动 ONNX / 想换更强的中文向量模型"，
代价是每次调用有网络延迟与费用。

**换模型必须重新标定阈值**：`VECTOR_MIN_SCORE=0.3` 是 jina-v2-base-zh 实测出来的
（相关查询 top1 约 0.40-0.54，无关查询仅 0.11-0.12）。不同模型的余弦分布不同，
直接沿用会把无关查询放进候选，或把真实命中挡在门外。
"""

from __future__ import annotations

import logging
import threading
import time
from functools import lru_cache
from typing import Any

from app.core.config import settings

logger = logging.getLogger(__name__)

_model: Any = None
_lock = threading.Lock()


class EmbeddingError(Exception):
    """模型不可用：本地加载失败，或云端未配置/鉴权失败/超时/维度不符。"""


def provider() -> str:
    """当前 provider：local | openai。"""
    return (settings.EMBEDDING_PROVIDER or "local").strip().lower()


def is_remote() -> bool:
    return provider() == "openai"


def describe() -> str:
    """给脚本/日志用的一行描述，避免"换了模型但没人发现"。"""
    return f"{provider()}:{settings.EMBEDDING_MODEL}:{settings.EMBEDDING_DIM}d"


# --------------------------------------------------------------------------- #
# 本地：fastembed + ONNX
# --------------------------------------------------------------------------- #
def get_model() -> Any:
    """懒加载并缓存本地 embedding 模型（线程安全，只加载一次）。"""
    global _model
    if is_remote():
        raise EmbeddingError("当前是云端 embedding 模式，没有本地模型可加载")
    if _model is not None:
        return _model
    with _lock:
        if _model is not None:
            return _model
        try:
            from fastembed import TextEmbedding
        except ImportError as exc:  # pragma: no cover - 依赖缺失时才会走到
            raise EmbeddingError("未安装 fastembed，无法使用本地向量检索") from exc
        try:
            logger.info("加载本地 embedding 模型 %s", settings.EMBEDDING_MODEL)
            _model = TextEmbedding(settings.EMBEDDING_MODEL)
        except Exception as exc:
            raise EmbeddingError(f"embedding 模型加载失败：{exc}") from exc
    return _model


# --------------------------------------------------------------------------- #
# 云端：任意 OpenAI 兼容 /v1/embeddings
# --------------------------------------------------------------------------- #
def _remote_client() -> Any:
    api_key = (settings.EMBEDDING_API_KEY or "").strip()
    if not api_key:
        raise EmbeddingError("EMBEDDING_PROVIDER=openai 但未配置 EMBEDDING_API_KEY")
    base_url = (settings.EMBEDDING_BASE_URL or "").strip()
    if not base_url:
        raise EmbeddingError(
            "EMBEDDING_PROVIDER=openai 但未配置 EMBEDDING_BASE_URL"
            "（例如 https://dashscope.aliyuncs.com/compatible-mode/v1）"
        )
    # 重试自己实现：要区分"可重试的限流/超时"与"不可重试的鉴权/参数错误"
    return _build_remote_client(api_key, base_url, settings.EMBEDDING_TIMEOUT_SECONDS)


@lru_cache(maxsize=2)
def _build_remote_client(api_key: str, base_url: str, timeout: int) -> Any:
    from openai import OpenAI

    return OpenAI(api_key=api_key, base_url=base_url, timeout=timeout, max_retries=0)


def _request_embeddings(client: Any, chunk: list[str]) -> list[list[float]]:
    from openai import (
        APIConnectionError,
        APITimeoutError,
        AuthenticationError,
        BadRequestError,
        InternalServerError,
        RateLimitError,
    )

    kwargs: dict[str, Any] = {"model": settings.EMBEDDING_MODEL, "input": chunk}
    if settings.EMBEDDING_SEND_DIMENSIONS:
        kwargs["dimensions"] = settings.EMBEDDING_DIM

    attempts = max(1, settings.EMBEDDING_MAX_RETRIES)
    last_error: Exception | None = None
    for attempt in range(attempts):
        try:
            response = client.embeddings.create(**kwargs)
        except AuthenticationError as exc:
            raise EmbeddingError("云端 embedding 鉴权失败，请检查 EMBEDDING_API_KEY") from exc
        except BadRequestError as exc:
            raise EmbeddingError(
                "云端 embedding 拒绝了请求，检查 EMBEDDING_MODEL / EMBEDDING_DIM / 批量大小："
                f"{exc}"
            ) from exc
        except (RateLimitError, APITimeoutError, APIConnectionError, InternalServerError) as exc:
            last_error = exc
            if attempt + 1 < attempts:
                delay = min(2**attempt, 8)
                logger.warning(
                    "云端 embedding 第 %s 次失败（%s），%.0fs 后重试",
                    attempt + 1,
                    type(exc).__name__,
                    delay,
                )
                time.sleep(delay)
            continue
        except Exception as exc:
            raise EmbeddingError(f"云端 embedding 调用失败：{exc}") from exc

        data = sorted(response.data, key=lambda item: item.index)
        vectors = [list(map(float, item.embedding)) for item in data]
        if len(vectors) != len(chunk):
            raise EmbeddingError(
                f"云端返回 {len(vectors)} 条向量，与请求的 {len(chunk)} 条不一致"
            )
        for vector in vectors:
            # 维度不符必须在这里拦住：写进 Qdrant 才会报 400，而且现场很难看出是配置问题
            if len(vector) != settings.EMBEDDING_DIM:
                raise EmbeddingError(
                    f"返回维度 {len(vector)} 与 EMBEDDING_DIM={settings.EMBEDDING_DIM} 不一致，"
                    "改维度后需要重建索引"
                )
        return vectors

    raise EmbeddingError(f"云端 embedding 重试 {attempts} 次仍失败：{last_error}")


def _embed_remote(texts: list[str], *, batch_size: int) -> list[list[float]]:
    client = _remote_client()
    vectors: list[list[float]] = []
    for start in range(0, len(texts), batch_size):
        chunk = [
            text if (text or "").strip() else " " for text in texts[start : start + batch_size]
        ]
        vectors.extend(_request_embeddings(client, chunk))
    return vectors


# --------------------------------------------------------------------------- #
# 对外接口
# --------------------------------------------------------------------------- #
def embed_documents(texts: list[str], *, batch_size: int | None = None) -> list[list[float]]:
    """批量编码（用于建索引）。空文本返回零向量由调用方过滤。"""
    if not texts:
        return []
    if is_remote():
        return _embed_remote(texts, batch_size=max(1, batch_size or settings.EMBEDDING_BATCH_SIZE))

    model = get_model()
    size = batch_size or 32
    vectors: list[list[float]] = []
    for start in range(0, len(texts), size):
        chunk = texts[start : start + size]
        vectors.extend([list(map(float, vector)) for vector in model.embed(chunk)])
    return vectors


def embed_query(text: str) -> list[float]:
    """编码单条查询。bge / jina 系列对短查询无需额外指令前缀。"""
    if not (text or "").strip():
        return []
    if is_remote():
        vectors = _embed_remote([text], batch_size=1)
        return vectors[0] if vectors else []

    model = get_model()
    vectors = list(model.embed([text]))
    if not vectors:
        return []
    return list(map(float, vectors[0]))


def is_available() -> bool:
    """不加载模型，只检查当前配置是否具备运行条件。"""
    if is_remote():
        return bool(
            (settings.EMBEDDING_API_KEY or "").strip()
            and (settings.EMBEDDING_BASE_URL or "").strip()
        )
    try:
        import fastembed  # noqa: F401
    except ImportError:
        return False
    return True
