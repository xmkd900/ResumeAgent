"""向量补位的行为契约。

设计前提（ADR-009）：向量只在 BM25 完全无结果时补位，不参与常规排序。
因此这里重点测"不干扰主路径"和"任何异常都能降级"，而不是精度。
"""

import pytest

from app.core.config import settings
from app.models import InterviewQuestion
from app.services import vector_store
from app.services.interview_context import _vector_fallback, search_bank_outcome


def _question(**overrides) -> InterviewQuestion:
    payload = {
        "domain": "backend",
        "position": "后端开发",
        "topic": "MySQL",
        "competency": "慢查询优化",
        "question_type": "concept",
        "difficulty": "mid",
        "content": "分页 limit 1000000 很慢，怎么优化？",
        "expected_points": ["延迟关联", "游标分页"],
        "rubric": {"must": ["能说出分页优化手段"]},
        "source": "manual",
        "status": "published",
        "version": 1,
        "tags": ["MySQL"],
    }
    payload.update(overrides)
    return InterviewQuestion(**payload)


@pytest.fixture
def vector_on(monkeypatch):
    monkeypatch.setattr(settings, "ENABLE_VECTOR_SEARCH", True)


@pytest.fixture
def vector_off(monkeypatch):
    monkeypatch.setattr(settings, "ENABLE_VECTOR_SEARCH", False)


def test_vector_fallback_disabled_by_default(monkeypatch, vector_off):
    """默认关闭：即使向量层能返回，也不该被调用。"""
    called = []
    monkeypatch.setattr(
        vector_store, "search_question_ids", lambda *a, **k: called.append(1) or [(1, 0.8)]
    )

    assert _vector_fallback([_question()], "随便", domain="backend", limit=3) == []
    assert called == []


def test_vector_fallback_returns_pool_members_only(monkeypatch, vector_on):
    """向量索引可能比 MySQL 旧：返回的 id 不在当前候选池里必须丢弃。"""
    question = _question(id=1)
    monkeypatch.setattr(
        vector_store, "search_question_ids", lambda *a, **k: [(1, 0.8), (99999, 0.7)]
    )

    got = _vector_fallback([question], "分页慢", domain="backend", limit=3)

    assert [item.id for item in got] == [1]


def test_vector_fallback_swallows_store_errors(monkeypatch, vector_on):
    """Qdrant 挂了不能影响主链路。"""
    def boom(*args, **kwargs):
        raise vector_store.VectorStoreError("qdrant down")

    monkeypatch.setattr(vector_store, "search_question_ids", boom)

    assert _vector_fallback([_question()], "分页慢", domain="backend", limit=3) == []


def test_vector_fallback_swallows_unexpected_errors(monkeypatch, vector_on):
    def boom(*args, **kwargs):
        raise RuntimeError("模型没下载")

    monkeypatch.setattr(vector_store, "search_question_ids", boom)

    assert _vector_fallback([_question()], "分页慢", domain="backend", limit=3) == []


def test_search_marks_vector_used_when_bm25_has_nothing(monkeypatch, vector_on, db_session):
    """BM25 无结果 + 向量有结果：返回结果并标记 vector_used。"""
    question = _question(content="缓存穿透怎么处理？")
    db_session.add(question)
    db_session.commit()
    # 查询与题干词面完全不重合，BM25 必然空手而归
    monkeypatch.setattr(
        vector_store, "search_question_ids", lambda *a, **k: [(question.id, 0.62)]
    )

    outcome = search_bank_outcome(
        db_session, domain="backend", query="那个东西不存在怎么办", limit=3
    )

    assert outcome.vector_used is True
    assert [item.id for item in outcome.questions] == [question.id]


def test_search_does_not_call_vector_when_bm25_has_results(monkeypatch, vector_on, db_session):
    """BM25 有结果时不得调用向量：避免稀释原本正确的排序。"""
    db_session.add(_question(content="分页 limit 1000000 很慢，怎么优化？"))
    db_session.commit()
    called = []
    monkeypatch.setattr(
        vector_store, "search_question_ids", lambda *a, **k: called.append(1) or []
    )

    outcome = search_bank_outcome(
        db_session, domain="backend", query="分页 limit 太慢怎么优化", limit=3
    )

    assert outcome.questions
    assert outcome.vector_used is False
    assert called == []
