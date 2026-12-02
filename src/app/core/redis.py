"""Redis 访问入口：缓存、限流、预算计数共用一条连接。

设计约束：
- Redis 在本项目里只放**热数据**（缓存、计数、checkpoint），挂了必须能降级，
  不能让业务请求因为 Redis 不可用而失败；
- 因此这里不做启动时强校验：连接失败由调用方捕获并走无缓存/不限流分支。
"""

import logging
from functools import lru_cache
from typing import Any

from redis import Redis

from app.core.config import settings

logger = logging.getLogger(__name__)


@lru_cache(maxsize=1)
def get_redis() -> Redis:
    """按配置构造客户端（懒加载、进程内复用连接池）。

    构造本身不连网，真正的连接错误在第一次命令时抛出，由调用方兜底。
    """
    return Redis.from_url(
        settings.REDIS_URL,
        decode_responses=True,
        socket_connect_timeout=0.3,
        socket_timeout=0.5,
        health_check_interval=30,
    )


def ping() -> bool:
    try:
        return bool(get_redis().ping())
    except Exception:  # noqa: BLE001 Redis 不可用只影响缓存与计数
        return False


def safe_get(key: str) -> Any | None:
    try:
        return get_redis().get(key)
    except Exception:  # noqa: BLE001
        return None


def safe_set(key: str, value: str, *, ttl_seconds: int) -> bool:
    try:
        return bool(get_redis().set(key, value, ex=ttl_seconds))
    except Exception:  # noqa: BLE001
        return False


def safe_incr(key: str, *, ttl_seconds: int) -> int | None:
    """自增并保证 key 有过期时间；失败返回 None（调用方按"未限流"处理）。"""
    try:
        client = get_redis()
        value = client.incr(key)
        if value == 1:
            client.expire(key, ttl_seconds)
        return int(value)
    except Exception:  # noqa: BLE001
        return None


def safe_incr_float(key: str, amount: float, *, ttl_seconds: int) -> float | None:
    try:
        client = get_redis()
        value = client.incrbyfloat(key, amount)
        if isinstance(value, float) and abs(value - amount) < 1e-12:
            client.expire(key, ttl_seconds)
        return float(value)
    except Exception:  # noqa: BLE001
        return None
