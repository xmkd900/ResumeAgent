"""幂等键、乐观锁与限流的测试。"""

import pytest
from fastapi import HTTPException
from sqlalchemy import text
from sqlalchemy.orm.exc import StaleDataError

from app.core.config import settings
from app.models import InterviewSession, User
from app.services.idempotency import IdempotencyError, abandon, begin, fingerprint, succeed


def _user(db) -> User:
    user = User(username="idem_user", password_hash="x")
    db.add(user)
    db.commit()
    return user


def test_replay_returns_first_result(db_session):
    user = _user(db_session)
    request_hash = fingerprint(1, "我的回答")

    claim = begin(db_session, user_id=user.id, key="k1", endpoint="answer", request_hash=request_hash)
    assert claim is not None and claim.replay is None

    succeed(db_session, claim, {"score": 80})

    again = begin(
        db_session, user_id=user.id, key="k1", endpoint="answer", request_hash=request_hash
    )
    assert again is not None
    assert again.replay == {"score": 80}


def test_same_key_different_body_rejected(db_session):
    user = _user(db_session)
    begin(
        db_session,
        user_id=user.id,
        key="k2",
        endpoint="answer",
        request_hash=fingerprint(1, "A"),
    )
    with pytest.raises(IdempotencyError) as exc:
        begin(
            db_session,
            user_id=user.id,
            key="k2",
            endpoint="answer",
            request_hash=fingerprint(1, "B"),
        )
    assert exc.value.status_code == 422


def test_in_progress_conflicts(db_session):
    user = _user(db_session)
    begin(db_session, user_id=user.id, key="k3", endpoint="answer", request_hash="h")
    with pytest.raises(IdempotencyError) as exc:
        begin(db_session, user_id=user.id, key="k3", endpoint="answer", request_hash="h")
    assert exc.value.status_code == 409


def test_failed_request_can_retry_with_same_key(db_session):
    user = _user(db_session)
    claim = begin(db_session, user_id=user.id, key="k4", endpoint="answer", request_hash="h")
    abandon(db_session, claim)
    retried = begin(db_session, user_id=user.id, key="k4", endpoint="answer", request_hash="h")
    assert retried is not None and retried.replay is None


def test_no_key_means_no_dedup(db_session):
    user = _user(db_session)
    assert begin(db_session, user_id=user.id, key=None, endpoint="answer", request_hash="h") is None
    assert begin(db_session, user_id=user.id, key="   ", endpoint="answer", request_hash="h") is None


def test_session_version_raises_on_stale_write(db_session):
    user = _user(db_session)
    session = InterviewSession(
        user_id=user.id,
        position="后端开发",
        status="ongoing",
        max_questions=12,
        min_questions=1,
        asked_count=1,
        briefing={"version": 1},
        coverage={"competencies": [], "claim_ids": []},
    )
    db_session.add(session)
    db_session.commit()

    # 模拟另一个请求先提交：版本号 +1，但本对象的快照仍是旧版本
    db_session.execute(
        text("UPDATE interview_session SET version = version + 1 WHERE id = :id"),
        {"id": session.id},
    )
    db_session.commit()

    session.position = "另一个岗位"
    with pytest.raises(StaleDataError):
        db_session.commit()
    db_session.rollback()


def test_rate_limit_raises_after_threshold(monkeypatch):
    from app.core import rate_limit

    monkeypatch.setattr(settings, "RATE_LIMIT_ENABLED", True)
    monkeypatch.setattr(rate_limit.redis_store, "safe_incr", lambda key, *, ttl_seconds: 3)

    limiter = rate_limit._make_limiter("test", 2)
    with pytest.raises(HTTPException) as exc:
        limiter(user=type("U", (), {"id": 7})())
    assert exc.value.status_code == 429
    assert "Retry-After" in (exc.value.headers or {})


def test_rate_limit_degrades_when_redis_down(monkeypatch):
    from app.core import rate_limit

    monkeypatch.setattr(settings, "RATE_LIMIT_ENABLED", True)
    monkeypatch.setattr(rate_limit.redis_store, "safe_incr", lambda key, *, ttl_seconds: None)

    limiter = rate_limit._make_limiter("test", 1)
    limiter(user=type("U", (), {"id": 8})())  # 不应抛异常


def test_answer_endpoint_replays_with_idempotency_key(client, monkeypatch):
    """同一 key 重复提交只执行一次；第二次直接回放首次结果。"""
    client.post(
        "/api/v1/auth/register",
        json={"username": "idem_api", "password": "pass1234"},
    )
    login = client.post(
        "/api/v1/auth/login",
        json={"username": "idem_api", "password": "pass1234"},
    )
    token = login.json()["access_token"]
    headers = {"Authorization": f"Bearer {token}", "Idempotency-Key": "answer-1"}

    calls = {"n": 0}

    def fake_submit(db, *, user_id, session_id, answer):
        from app.schemas.interview import AnswerResponse, JudgementOut

        calls["n"] += 1
        return AnswerResponse(
            judgement=JudgementOut(verdict="good", score=88),
            asked_count=2,
            max_questions=12,
        )

    monkeypatch.setattr("app.api.v1.interviews.submit_answer", fake_submit)

    first = client.post(
        "/api/v1/interviews/999/answer", headers=headers, json={"answer": "我的回答"}
    )
    second = client.post(
        "/api/v1/interviews/999/answer", headers=headers, json={"answer": "我的回答"}
    )

    assert first.status_code == 200
    assert second.status_code == 200
    assert calls["n"] == 1
    assert first.json() == second.json()
    assert second.json()["judgement"]["score"] == 88
