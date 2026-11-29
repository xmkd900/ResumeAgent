"""本地 embedding 封装（fastembed + ONNX，不依赖 torch）。

职责边界：
- 只负责"文本 → 向量"，不做检索、不做缓存策略；
- 模型单例：首次调用约 10s 加载，之后常驻进程；
- **不在热路径自动加载**：调用方必须先确认要用向量检索，再触发。

"""

from __future__ import annotations

import logging
import threading
from typing import Any

from app.core.config import settings

logger = logging.getLogger(__name__)

_model: Any = None
_lock = threading.Lock()


class EmbeddingError(Exception):
    """模型不可用（未安装、下载失败）。"""


def get_model() -> Any:
    """懒加载并缓存 embedding 模型（线程安全，只加载一次）。"""
    global _model
    if _model is not None:
        return _model
    with _lock:
        if _model is not None:
            return _model
        try:
            from fastembed import TextEmbedding
        except ImportError as exc:  # pragma: no cover - 依赖缺失时才会走到
            raise EmbeddingError("未安装 fastembed，无法使用向量检索") from exc
        try:
            logger.info("加载 embedding 模型 %s", settings.EMBEDDING_MODEL)
            _model = TextEmbedding(settings.EMBEDDING_MODEL)
        except Exception as exc:  # 下载/网络失败都要能降级
            raise EmbeddingError(f"embedding 模型加载失败：{exc}") from exc
    return _model


def embed_documents(texts: list[str], *, batch_size: int = 32) -> list[list[float]]:
    """批量编码（用于建索引）。空文本返回零向量由调用方过滤。"""
    if not texts:
        return []
    model = get_model()
    vectors: list[list[float]] = []
    for start in range(0, len(texts), batch_size):
        chunk = texts[start : start + batch_size]
        vectors.extend(
            [list(map(float, vector)) for vector in model.embed(chunk)]
        )
    return vectors


def embed_query(text: str) -> list[float]:
    """编码单条查询。bge 系列对短查询无需额外指令前缀。"""
    if not (text or "").strip():
        return []
    model = get_model()
    vectors = list(model.embed([text]))
    if not vectors:
        return []
    return list(map(float, vectors[0]))


def is_available() -> bool:
    """不加载模型，只检查依赖是否安装（用于启动时判断要不要提示）。"""
    try:
        import fastembed  # noqa: F401
    except ImportError:
        return False
    return True
