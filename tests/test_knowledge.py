"""知识库检索与讲解接入的行为契约。

重点不是精度（那是数据质量问题），而是：
1. 检索失败/不可用时必须能降级；
2. 不相关的条目不能被塞进讲解（错讲解比没讲解更糟）；
3. 讲解的引用编号必须与 sources 对齐。
"""

import pytest

from app.models import KbChunk, KbDocument, User, WeakPoint
from app.services import growth, knowledge
from app.services.knowledge import KbHit


def _hit(title: str, question: str, answer: str, tags: list[str], score: float = 0.6) -> KbHit:
    return KbHit(
        chunk_id=1,
        question=question,
        answer=answer,
        tags=tags,
        document_title=title,
        source="测试出处",
        source_url="",
        score=score,
    )


def test_keyword_search_works_without_vector(db_session, monkeypatch):
    """Qdrant 不可用时退回关键词匹配，不能返回空。"""
    doc = KbDocument(title="MySQL 索引", source="测试", version="v1", chunk_count=1)
    db_session.add(doc)
    db_session.flush()
    db_session.add(
        KbChunk(
            document_id=doc.id,
            chunk_index=1,
            question="为什么用 B+ 树做索引？",
            answer="因为扇出大、树矮、范围查询友好。" * 3,
            tags=["索引", "B+树"],
            enabled=True,
        )
    )
    db_session.commit()

    monkeypatch.setattr(knowledge.vector_store, "get_client", lambda: None)

    hits = knowledge.search(db_session, "B+树 索引", limit=2)

    assert hits
    assert "B+ 树" in hits[0].question
    assert hits[0].document_title == "MySQL 索引"


def test_keyword_search_returns_empty_when_nothing_matches(db_session, monkeypatch):
    monkeypatch.setattr(knowledge.vector_store, "get_client", lambda: None)
    assert knowledge.search(db_session, "量子计算 超导", limit=2) == []


def test_pick_relevant_rejects_off_topic_hit():
    """查「事务隔离」命中「分布式事务」时必须拒掉，而不是硬塞。"""
    off_topic = _hit(
        "消息队列与分布式事务",
        "本地消息表和事务消息有什么区别？",
        "本地消息表是在业务库里建 outbox 表……",
        ["分布式事务", "本地消息表"],
    )

    assert growth._pick_relevant([off_topic], "事务隔离") is None


def test_pick_relevant_accepts_matching_hit():
    on_topic = _hit(
        "MySQL 事务、锁与 MVCC",
        "四种隔离级别分别解决了什么问题？",
        "读未提交会脏读……",
        ["MySQL", "隔离级别", "事务"],
    )

    picked = growth._pick_relevant([on_topic], "事务隔离")

    assert picked is not None
    assert picked.document_title == "MySQL 事务、锁与 MVCC"


def test_knowledge_query_drops_generic_gap_words(sample_weak_point):
    """缺口里的模板词不该被拼进检索 query。"""
    sample_weak_point.topic = "事务隔离"
    sample_weak_point.gap_point = "没讲到：结合具体场景或数据说明"

    assert growth._knowledge_query(sample_weak_point) == "事务隔离"


def test_knowledge_query_keeps_specific_gap(sample_weak_point):
    sample_weak_point.topic = "TCP"
    sample_weak_point.gap_point = "全双工，两个方向需分别关闭"

    query = growth._knowledge_query(sample_weak_point)

    assert "TCP" in query
    assert "全双工" in query


def test_fallback_content_uses_knowledge_and_aligns_citations(
    sample_weak_point, monkeypatch
):
    """有知识库条目时，讲解正文与来源编号必须一一对应。"""
    hit = _hit(
        "MySQL 事务、锁与 MVCC",
        "四种隔离级别分别解决了什么问题？",
        "读未提交会脏读；读已提交解决脏读但挡不住不可重复读。" * 3,
        ["MySQL", "隔离级别", "事务"],
    )
    monkeypatch.setattr(growth, "_knowledge_hits", lambda *a, **k: [hit])

    content = growth._fallback_content(sample_weak_point, [], [hit])

    assert content.intro
    assert "[1]" in content.intro[0]
    assert content.sources[0].idx == 1
    assert "知识库" in content.sources[0].title


def test_fallback_content_without_knowledge_falls_back_to_feedback(sample_weak_point):
    sample_weak_point.last_evidence = "没讲到：事务边界要放在 service 层"

    content = growth._fallback_content(sample_weak_point, [], [])

    assert any("上一场面试暴露的问题" in para for para in content.intro)


@pytest.fixture
def sample_weak_point(db_session):
    user = User(username=f"kb_user_{id(db_session)}", password_hash="x")
    db_session.add(user)
    db_session.flush()
    point = WeakPoint(
        user_id=user.id,
        topic="事务隔离",
        domain="backend",
        source="interview",
        severity="medium",
        mastery_score=30,
        gap_point="没讲到：结合具体场景或数据说明",
        status="open",
    )
    db_session.add(point)
    db_session.commit()
    db_session.refresh(point)
    return point
