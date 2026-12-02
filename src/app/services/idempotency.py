"""回答提交的幂等层。

重复提交是这个产品最常见的真实问题：用户看到"正在判卷"卡住就会再点一次，
而一次提交会触发判卷 + 出题两次模型调用。只靠前端禁用按钮不够，
所以用 `Idempotency-Key` 在服务端做一次真正的去重。

语义：
- 同一 (user, key, 请求体) 只有第一次执行；
- 重复请求返回首次结果（流式也回放同一份 result 事件）；
- 同 key 不同请求体直接拒绝（422），避免把 A 题的结果回放给 B 题；
- 执行失败会删掉占位行，允许用同一个 key 重试。
"""

import hashlib
import logging
from contextlib import suppress
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import settings
from app.models import IdempotencyKey

logger = logging.getLogger(__name__)


class IdempotencyError(Exception):
    """幂等相关的客户端错误；status_code 供 API 层透传。"""

    def __init__(self, message: str, status_code: int = 409):
        super().__init__(message)
        self.status_code = status_code


@dataclass(slots=True)
class Claim:
    """一次幂等占位：row_id 非空即代表"这次由我执行"。"""

    row_id: int
    replay: dict | None = None


def fingerprint(*parts: object) -> str:
    """请求体指纹：同一 key 换内容必须能发现。"""
    raw = "\n".join(str(part) for part in parts)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _replay_or_conflict(row: IdempotencyKey, request_hash: str) -> Claim:
    if row.request_hash and row.request_hash != request_hash:
        raise IdempotencyError("同一 Idempotency-Key 不能用于不同请求", 422)
    if row.status == "done" and row.response is not None:
        return Claim(row_id=row.id, replay=dict(row.response))
    raise IdempotencyError("该请求正在处理中，请勿重复提交", 409)


def begin(
    db: Session,
    *,
    user_id: int,
    key: str | None,
    endpoint: str,
    request_hash: str,
) -> Claim | None:
    """占位并立即提交：并发请求必须能立刻看见"已有人在处理"。

    这里单独 commit 不会丢业务数据——调用点都在业务写入之前。
    """
    if not key:
        return None
    cleaned = key.strip()
    if not cleaned:
        return None
    if len(cleaned) > 128:
        raise IdempotencyError("Idempotency-Key 过长（上限 128 字符）", 400)

    existing = db.scalar(
        select(IdempotencyKey).where(
            IdempotencyKey.user_id == user_id,
            IdempotencyKey.key_value == cleaned,
        )
    )
    if existing is not None:
        return _replay_or_conflict(existing, request_hash)

    row = IdempotencyKey(
        user_id=user_id,
        key_value=cleaned,
        endpoint=endpoint,
        request_hash=request_hash,
        status="in_progress",
    )
    db.add(row)
    try:
        db.commit()
    except IntegrityError:
        # 并发下另一个请求先插入成功：回滚后按"已存在"重新判定
        db.rollback()
        existing = db.scalar(
            select(IdempotencyKey).where(
                IdempotencyKey.user_id == user_id,
                IdempotencyKey.key_value == cleaned,
            )
        )
        if existing is None:
            raise IdempotencyError("幂等键冲突，请重试", 409) from None
        return _replay_or_conflict(existing, request_hash)

    _purge_expired(db, user_id)
    return Claim(row_id=row.id)


def succeed(
    db: Session, claim: Claim | None, payload: dict, *, status_code: int = 200
) -> None:
    """把首次执行结果写回占位行；写失败只告警，不影响已经返回给用户的结果。"""
    if claim is None:
        return
    try:
        row = db.get(IdempotencyKey, claim.row_id)
        if row is None:
            return
        row.status = "done"
        row.response = payload
        row.status_code = status_code
        db.commit()
    except Exception:
        logger.warning("幂等结果回写失败（row=%s）", claim.row_id, exc_info=True)
        with suppress(Exception):
            db.rollback()


def abandon(db: Session, claim: Claim | None) -> None:
    """执行失败时删占位，允许同 key 重试。"""
    if claim is None:
        return
    try:
        db.execute(delete(IdempotencyKey).where(IdempotencyKey.id == claim.row_id))
        db.commit()
    except Exception:
        logger.warning("幂等占位清理失败（row=%s）", claim.row_id, exc_info=True)
        with suppress(Exception):
            db.rollback()


def _purge_expired(db: Session, user_id: int) -> None:
    """顺手清理该用户的过期键；失败忽略（不影响主流程）。"""
    cutoff = datetime.now() - timedelta(hours=settings.IDEMPOTENCY_TTL_HOURS)
    try:
        db.execute(
            delete(IdempotencyKey).where(
                IdempotencyKey.user_id == user_id,
                IdempotencyKey.created_at < cutoff,
            )
        )
        db.commit()
    except Exception:  # noqa: BLE001
        db.rollback()
