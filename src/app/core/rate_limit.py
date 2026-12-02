"""按用户的滑窗限流。

放在 Redis 里的原因很简单：多进程/多 worker 下进程内计数不准，
而限流的意义就是"跨请求、跨 worker 的同一把尺"。
Redis 不可用时放行——限流是防滥用，不是正确性依赖。
"""

import logging
import time

from fastapi import Depends, HTTPException

from app.core import redis as redis_store
from app.core.config import settings
from app.core.dependencies import get_current_user
from app.models import User

logger = logging.getLogger(__name__)


def _retry_after() -> str:
    now = int(time.time())
    return str(max(1, 60 - now % 60))


def _make_limiter(scope: str, per_minute: int):
    def limiter(user: User = Depends(get_current_user)) -> None:
        if not settings.RATE_LIMIT_ENABLED or per_minute <= 0:
            return
        bucket = int(time.time() // 60)
        key = f"rl:{scope}:{user.id}:{bucket}"
        # 窗口 70s：跨分钟边界时旧 key 还能活一会儿，避免刚重置就漏放
        count = redis_store.safe_incr(key, ttl_seconds=70)
        if count is None:
            return
        if count > per_minute:
            logger.warning("限流触发 scope=%s user=%s count=%s", scope, user.id, count)
            raise HTTPException(
                status_code=429,
                detail=f"请求过于频繁（{scope} 每分钟上限 {per_minute} 次），请稍后再试",
                headers={"Retry-After": _retry_after()},
            )

    return limiter


# LLM 调用密集的接口（建会话、提交回答、判卷、诊断、练习）
llm_rate_limit = _make_limiter("llm", settings.RATE_LIMIT_LLM_PER_MINUTE)
# 普通读写接口
general_rate_limit = _make_limiter("api", settings.RATE_LIMIT_GENERAL_PER_MINUTE)
