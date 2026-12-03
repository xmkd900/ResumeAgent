"""LLM 观测、精确缓存与预算熔断的单元测试。

这些能力默认开启，但 conftest 在单测里统一关掉（可离线、可重复）；
本文用 monkeypatch 单独打开，并注入假 Redis / 测试 Session。
"""

from decimal import Decimal
from types import SimpleNamespace
from typing import ClassVar

import pytest
from sqlalchemy import select

from app.core.config import settings
from app.models import LlmCallLog, User
from app.observability import llm_log


@pytest.fixture
def fake_redis(monkeypatch):
    """最小 Redis 替身：只实现本模块用到的 get/set/incrbyfloat。"""
    store: dict[str, str] = {}
    monkeypatch.setattr(llm_log.redis_store, "safe_get", lambda key: store.get(key))
    monkeypatch.setattr(
        llm_log.redis_store,
        "safe_set",
        lambda key, value, *, ttl_seconds: store.__setitem__(key, value) is None,
    )
    monkeypatch.setattr(
        llm_log.redis_store,
        "safe_incr_float",
        lambda key, amount, *, ttl_seconds: float(store.get(key, 0)) + amount,
    )
    llm_log._fallback_spend.clear()
    return store


def _user(db) -> User:
    user = User(username="obs_user", password_hash="x")
    db.add(user)
    db.commit()
    return user


def test_compute_cost_uses_configured_price(monkeypatch):
    monkeypatch.setattr(settings, "LLM_PRICE_INPUT_PER_1K", 1.0)
    monkeypatch.setattr(settings, "LLM_PRICE_OUTPUT_PER_1K", 2.0)
    assert llm_log.compute_cost(1500, 500) == Decimal("2.5")
    assert llm_log.compute_cost(None, None) == Decimal(0)


def test_cache_key_is_stable_and_sensitive():
    messages = [{"role": "user", "content": "同一段回答"}]
    key = llm_log.cache_key(
        messages, model="m", temperature=0.2, max_tokens=100, json_mode=True
    )
    assert key.startswith(llm_log.CACHE_PREFIX)
    assert key == llm_log.cache_key(
        messages, model="m", temperature=0.2, max_tokens=100, json_mode=True
    )
    # 换 temperature / 换内容都必须换 key，否则会回放错误的判卷
    assert key != llm_log.cache_key(
        messages, model="m", temperature=0.5, max_tokens=100, json_mode=True
    )
    assert key != llm_log.cache_key(
        [{"role": "user", "content": "另一段"}],
        model="m",
        temperature=0.2,
        max_tokens=100,
        json_mode=True,
    )


def test_record_call_persists_cost(monkeypatch, db_session, session_factory):
    monkeypatch.setattr(settings, "LLM_LOG_ENABLED", True)
    monkeypatch.setattr(settings, "LLM_DAILY_BUDGET_YUAN", 0.0)
    monkeypatch.setattr(llm_log, "SessionLocal", session_factory)
    user = _user(db_session)

    llm_log.record_call(
        scene="judge",
        model="fake-model",
        latency_ms=321,
        prompt_tokens=1000,
        completion_tokens=200,
        status="ok",
        user_id=user.id,
        session_id=42,
    )

    row = db_session.scalar(select(LlmCallLog).where(LlmCallLog.user_id == user.id))
    assert row is not None
    assert row.scene == "judge"
    assert row.session_id == 42
    assert row.latency_ms == 321
    assert row.cache_hit is False
    assert float(row.cost_yuan) == pytest.approx(
        float(llm_log.compute_cost(1000, 200)), rel=1e-6
    )


def test_cache_roundtrip(fake_redis):
    key = "llmcache:test"
    llm_log.set_cached(
        key, content='{"ok": true}', model="m", prompt_tokens=10, completion_tokens=5
    )
    hit = llm_log.get_cached(key)
    assert hit is not None
    assert hit["content"] == '{"ok": true}'
    assert hit["prompt_tokens"] == 10


def test_budget_exceeded_reads_db_when_redis_empty(
    monkeypatch, fake_redis, db_session, session_factory
):
    monkeypatch.setattr(settings, "LLM_LOG_ENABLED", True)
    monkeypatch.setattr(llm_log, "SessionLocal", session_factory)
    monkeypatch.setattr(settings, "LLM_DAILY_BUDGET_YUAN", 0.01)
    user = _user(db_session)

    db_session.add(
        LlmCallLog(
            user_id=user.id,
            scene="judge",
            model="m",
            prompt_tokens=1,
            completion_tokens=1,
            cost_yuan=Decimal("0.02"),
            latency_ms=1,
            status="ok",
        )
    )
    db_session.commit()
    llm_log._fallback_spend.clear()

    assert llm_log.budget_exceeded(user.id) is True
    # 未配置预算时不拦截
    monkeypatch.setattr(settings, "LLM_DAILY_BUDGET_YUAN", 0.0)
    assert llm_log.budget_exceeded(user.id) is False


def test_chat_hits_cache_and_login_is_skipped(monkeypatch, fake_redis, db_session, session_factory):
    """第二次相同 prompt 不应再调用模型，且日志里记 cache_hit、成本为 0。"""
    from app.llm import client as llm_client

    calls = {"n": 0}

    class _Choice:
        message = SimpleNamespace(content='{"ok": true}')
        finish_reason = "stop"

    class _Response:
        choices: ClassVar[list] = [_Choice()]
        model = "fake-model"
        usage = SimpleNamespace(prompt_tokens=11, completion_tokens=7)

    class _Completions:
        def create(self, **kwargs):
            calls["n"] += 1
            return _Response()

    fake_client = SimpleNamespace(chat=SimpleNamespace(completions=_Completions()))

    monkeypatch.setattr(settings, "LLM_LOG_ENABLED", True)
    monkeypatch.setattr(settings, "LLM_CACHE_ENABLED", True)
    monkeypatch.setattr(settings, "LLM_DAILY_BUDGET_YUAN", 0.0)
    monkeypatch.setattr(llm_log, "SessionLocal", session_factory)
    monkeypatch.setattr(llm_client, "get_client", lambda: fake_client)

    first = llm_client.chat([{"role": "user", "content": "同一段"}], max_tokens=50)
    second = llm_client.chat([{"role": "user", "content": "同一段"}], max_tokens=50)

    assert calls["n"] == 1
    assert first.cached is False
    assert second.cached is True
    assert second.content == first.content

    rows = list(db_session.scalars(select(LlmCallLog).order_by(LlmCallLog.id)).all())
    assert [row.status for row in rows] == ["ok", "cache_hit"]
    assert rows[1].cache_hit is True
    assert float(rows[1].cost_yuan) == 0.0
