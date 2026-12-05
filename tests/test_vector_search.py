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


def test_search_does_not_call_vector_when_bm25_fills_limit(monkeypatch, vector_on, db_session):
    """BM25 已凑满 limit 时不得调用向量：避免多一次 embedding 开销。

    注意这里与「有结果就不补」的区别（2026-12-05 调整）：现在 BM25 结果
    **不足 limit** 时会用向量补末位，所以断言条件是"凑满"而不是"非空"。
    """
    for index in range(4):
        db_session.add(_question(content=f"分页 limit {index} 很深，怎么优化？"))
    db_session.commit()
    called = []
    monkeypatch.setattr(
        vector_store, "search_question_ids", lambda *a, **k: called.append(1) or []
    )

    outcome = search_bank_outcome(
        db_session, domain="backend", query="分页 limit 太慢怎么优化", limit=2
    )

    assert outcome.questions
    assert len(outcome.questions) >= 2
    assert outcome.vector_used is False
    assert called == []


def test_search_supplements_tail_without_reordering(monkeypatch, vector_on, db_session):
    """BM25 结果不足 limit 时用向量补末位，且**不得改动已有顺序**。

    这是 2026-12-05 的核心取舍：实测"替换成向量"会让金标召回 0.683→0.629（倒退），
    而"补末位"保留 BM25 既有排序、只在后面追加新题目，不会挤掉已命中的正确结果。
    """
    target = _question(content="分页 limit 1000000 很慢，怎么优化？")
    db_session.add(target)
    db_session.commit()

    extra = _question(content="Redis 缓存穿透怎么处理？")
    db_session.add(extra)
    db_session.commit()

    monkeypatch.setattr(
        vector_store, "search_question_ids", lambda *a, **k: [(extra.id, 0.9)]
    )

    outcome = search_bank_outcome(
        db_session, domain="backend", query="分页 limit 太慢怎么优化", limit=5
    )

    ids = [item.id for item in outcome.questions]
    assert outcome.vector_used is True
    # BM25 命中的结果必须仍在第一位，不能被向量结果挤走
    assert ids[0] == target.id
    # 向量结果只能追加在后面
    assert extra.id in ids
    assert ids.index(target.id) < ids.index(extra.id)


def test_search_never_exceeds_limit_after_supplement(monkeypatch, vector_on, db_session):
    """补末位不得让候选超过 limit 条。"""
    db_session.add(_question(content="分页 limit 很深，怎么优化？"))
    db_session.commit()
    extras = []
    for index in range(10):
        item = _question(content=f"无关题目 {index}：关于消息队列的顺序消费")
        db_session.add(item)
        extras.append(item)
    db_session.commit()

    monkeypatch.setattr(
        vector_store,
        "search_question_ids",
        lambda *a, **k: [(item.id, 0.9) for item in extras],
    )

    outcome = search_bank_outcome(
        db_session, domain="backend", query="分页 limit 太慢怎么优化", limit=3
    )

    assert len(outcome.questions) <= 3
