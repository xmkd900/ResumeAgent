"""LLM 调用日志、成本估算、精确缓存与当日预算。

三个职责都放在这里，是因为它们共享同一个"这次调用花了多少"的口径：
缓存命中要记 0 成本、预算要累加真实成本、报表要按场景聚合成本。

写入策略：用独立的 `SessionLocal` 短事务，不加入业务事务——
业务回滚不能抹掉"模型已经调用过、钱已经花了"这一事实。
"""

import hashlib
import json
import logging
from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import func, select

from app.core import redis as redis_store
from app.core.config import settings
from app.db.session import SessionLocal
from app.models import LlmCallLog
from app.observability.context import current_scene, current_session_id, current_user_id

logger = logging.getLogger(__name__)

CACHE_PREFIX = "llmcache:"
BUDGET_PREFIX = "budget:"

# Redis 不可用时的兜底：进程内缓存当日花费，避免每次调用都打 DB
_fallback_spend: dict[int, tuple[float, datetime]] = {}
_FALLBACK_TTL_SECONDS = 60


# --------------------------------------------------------------------------- #
# 成本
# --------------------------------------------------------------------------- #
def is_priced() -> bool:
    return settings.LLM_PRICE_INPUT_PER_1K > 0 or settings.LLM_PRICE_OUTPUT_PER_1K > 0


def compute_cost(prompt_tokens: int | None, completion_tokens: int | None) -> Decimal:
    """按配置单价估算成本（元）。

    单价是"元/1K token"，不同模型差异很大，所以必须由 .env 覆盖；
    这里不做模型名到单价的硬编码映射——写死价格迟早会误导报表。
    """
    prompt = max(0, int(prompt_tokens or 0))
    completion = max(0, int(completion_tokens or 0))
    amount = (
        prompt / 1000 * settings.LLM_PRICE_INPUT_PER_1K
        + completion / 1000 * settings.LLM_PRICE_OUTPUT_PER_1K
    )
    return Decimal(str(round(amount, 6)))


# --------------------------------------------------------------------------- #
# 精确缓存
# --------------------------------------------------------------------------- #
def cache_key(
    messages: list[dict[str, str]],
    *,
    model: str,
    temperature: float,
    max_tokens: int,
    json_mode: bool,
) -> str:
    """全量 prompt 哈希。

    把采样参数也放进 key：同一 prompt 换个 temperature 就是另一种输出，
    不能复用。哈希本身不含明文，Redis 里不出现简历与回答正文。
    """
    payload = json.dumps(
        {
            "model": model,
            "temperature": temperature,
            "max_tokens": max_tokens,
            "json_mode": json_mode,
            "messages": messages,
        },
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return CACHE_PREFIX + hashlib.sha256(payload.encode("utf-8")).hexdigest()


def get_cached(key: str) -> dict[str, Any] | None:
    raw = redis_store.safe_get(key)
    if not raw:
        return None
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        return None
    return data if isinstance(data, dict) and "content" in data else None


def set_cached(key: str, *, content: str, model: str, prompt_tokens: int, completion_tokens: int) -> None:
    redis_store.safe_set(
        key,
        json.dumps(
            {
                "content": content,
                "model": model,
                "prompt_tokens": prompt_tokens,
                "completion_tokens": completion_tokens,
            },
            ensure_ascii=False,
        ),
        ttl_seconds=settings.LLM_CACHE_TTL_SECONDS,
    )


# --------------------------------------------------------------------------- #
# 当日预算
# --------------------------------------------------------------------------- #
def _today_key(user_id: int) -> str:
    return f"{BUDGET_PREFIX}{user_id}:{datetime.now():%Y%m%d}"


def today_spend(user_id: int) -> float:
    """当日累计成本（元）。Redis 优先，失败则回落到 DB 并做 60s 进程内缓存。"""
    cached = redis_store.safe_get(_today_key(user_id))
    if cached is not None:
        try:
            return float(cached)
        except (TypeError, ValueError):
            pass

    now = datetime.now()
    memo = _fallback_spend.get(user_id)
    if memo and (now - memo[1]).total_seconds() < _FALLBACK_TTL_SECONDS:
        return memo[0]

    try:
        with SessionLocal() as db:
            total = db.scalar(
                select(func.coalesce(func.sum(LlmCallLog.cost_yuan), 0)).where(
                    LlmCallLog.user_id == user_id,
                    LlmCallLog.created_at >= now.replace(hour=0, minute=0, second=0, microsecond=0),
                )
            )
        spend = float(total or 0)
    except Exception:  # noqa: BLE001 预算查询失败不能阻断业务
        logger.warning("预算查询失败，按未超预算处理")
        return 0.0

    _fallback_spend[user_id] = (spend, now)
    return spend


def budget_exceeded(user_id: int | None) -> bool:
    """是否已用完当日预算；未配置预算或无法归因用户时不拦。"""
    if not settings.LLM_DAILY_BUDGET_YUAN or user_id is None:
        return False
    return today_spend(user_id) >= settings.LLM_DAILY_BUDGET_YUAN


def add_spend(user_id: int | None, amount: Decimal) -> None:
    if user_id is None or amount <= 0:
        return
    redis_store.safe_incr_float(
        _today_key(user_id), float(amount), ttl_seconds=60 * 60 * 48
    )
    memo = _fallback_spend.get(user_id)
    if memo:
        _fallback_spend[user_id] = (memo[0] + float(amount), datetime.now())


# --------------------------------------------------------------------------- #
# 落库
# --------------------------------------------------------------------------- #
def record_call(
    *,
    scene: str,
    model: str,
    latency_ms: int,
    prompt_tokens: int | None,
    completion_tokens: int | None,
    status: str,
    cache_hit: bool = False,
    error_kind: str | None = None,
    user_id: int | None = None,
    session_id: int | None = None,
    cost_yuan: Decimal | None = None,
) -> None:
    """写一条调用日志；任何异常都只告警，不影响主链路。"""
    if not settings.LLM_LOG_ENABLED:
        return

    cost = cost_yuan if cost_yuan is not None else compute_cost(prompt_tokens, completion_tokens)
    resolved_user = user_id if user_id is not None else current_user_id()
    resolved_session = session_id if session_id is not None else current_session_id()
    try:
        with SessionLocal() as db:
            db.add(
                LlmCallLog(
                    user_id=resolved_user,
                    session_id=resolved_session,
                    scene=scene or current_scene(),
                    model=model or settings.LLM_MODEL,
                    prompt_tokens=max(0, int(prompt_tokens or 0)),
                    completion_tokens=max(0, int(completion_tokens or 0)),
                    cost_yuan=cost,
                    latency_ms=max(0, int(latency_ms)),
                    status=status,
                    cache_hit=cache_hit,
                    error_kind=error_kind,
                )
            )
            db.commit()
    except Exception:
        logger.warning("LLM 调用日志写入失败（scene=%s status=%s）", scene, status, exc_info=True)
        return

    if status == "ok" and not cache_hit:
        add_spend(resolved_user, cost)
