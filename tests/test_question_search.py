"""题库检索的行为契约。

这些测试锁住三件容易退化的事：
1. 完全无关的查询不能返回"随机题"；
2. 结构化过滤失败必须被标记，而不是静默回退；
3. 检索文档以题干为主，评分要点不能主导召回。
"""

from app.models import InterviewQuestion
from app.services.interview_context import (
    DOMAIN_TERMS,
    FIELD_WEIGHTS,
    rank_by_bm25f,
    search_bank,
    search_bank_outcome,
)


def _question(**overrides) -> InterviewQuestion:
    payload = {
        "domain": "backend",
        "position": "后端开发",
        "topic": "MySQL",
        "competency": "联合索引",
        "question_type": "concept",
        "difficulty": "mid",
        "content": "联合索引的最左前缀原则是什么？",
        "expected_points": ["等值条件列在前", "范围条件破坏排序"],
        "rubric": {"must": ["能说清最左前缀"]},
        "source": "manual",
        "status": "published",
        "version": 1,
        "tags": ["MySQL", "索引"],
    }
    payload.update(overrides)
    return InterviewQuestion(**payload)


def test_irrelevant_query_returns_nothing(db_session):
    """题库里没有的内容，必须返回空，而不是 top-3 随机题。"""
    db_session.add(_question())
    db_session.commit()

    outcome = search_bank_outcome(
        db_session, domain="backend", query="kubernetes helm chart"
    )

    assert outcome.questions == []
    assert outcome.degraded is True
    assert any("不相关" in reason for reason in outcome.reasons)


def test_stopwords_prevent_question_word_hits(db_session):
    """「如何/怎么/做」这类疑问词不该把无关题拉进来。"""
    db_session.add(_question(content="你会怎么做缓存预热？", expected_points=["预热"]))
    db_session.commit()

    outcome = search_bank_outcome(db_session, domain="backend", query="如何做红烧肉")

    assert outcome.questions == []


def test_missing_competency_is_flagged(db_session):
    """能力项不在题库时必须标记，调用方才知道候选与意图无关。"""
    db_session.add(_question())
    db_session.commit()

    outcome = search_bank_outcome(
        db_session, domain="backend", competency="不存在的技术栈", limit=3
    )

    assert outcome.degraded is True
    assert outcome.competency_missed is True
    assert outcome.difficulty_missed is False
    assert outcome.questions  # 非 strict 模式仍回退给候选


def test_missing_competency_strict_returns_empty(db_session):
    """strict 模式下宁可没有候选，也不要用错的考点。"""
    db_session.add(_question())
    db_session.commit()

    outcome = search_bank_outcome(
        db_session, domain="backend", competency="不存在的技术栈", strict=True
    )

    assert outcome.questions == []
    assert outcome.competency_missed is True


def test_missing_difficulty_keeps_related_questions(db_session):
    """难度没有对应档位时保留题目（内容仍相关），但必须标记。"""
    db_session.add(_question(difficulty="senior"))
    db_session.commit()

    outcome = search_bank_outcome(
        db_session, domain="backend", competency="联合索引", difficulty="junior"
    )

    assert outcome.difficulty_missed is True
    assert outcome.competency_missed is False
    assert outcome.questions


def test_expected_points_do_not_drive_retrieval(db_session):
    """要点不参与索引：只有要点命中、题干不含该词的题不该被召回。"""
    title_hit = _question(
        content="布隆过滤器怎么防止缓存穿透？",
        expected_points=["空值缓存兜底"],
    )
    points_hit = _question(
        content="如何设计缓存容量？",
        expected_points=["布隆过滤器可以降低穿透"],
    )
    db_session.add_all([title_hit, points_hit])
    db_session.commit()

    scores, coverage = rank_by_bm25f([title_hit, points_hit], "布隆过滤器")

    assert scores[title_hit.id] > 0
    assert scores[points_hit.id] == 0
    assert coverage[points_hit.id] == 0
    assert "expected_points" not in FIELD_WEIGHTS


def test_domain_terms_removed_from_index(db_session):
    """domain 已限定池子，领域词没有区分度。"""
    db_session.add(_question(content="前端内存泄漏怎么排查？", competency="监控"))
    db_session.commit()

    _scores, coverage = rank_by_bm25f(
        [_question(content="前端内存泄漏怎么排查？", competency="监控")], "前端内存泄漏"
    )

    assert "前端" in DOMAIN_TERMS
    # 剥离"前端"后只剩两个检索词，覆盖率按 2 个词计算
    assert all(value <= 1.0 for value in coverage.values())


def test_search_bank_keeps_list_interface(db_session):
    """兼容接口仍返回题目列表。"""
    db_session.add(_question())
    db_session.commit()

    questions = search_bank(db_session, domain="backend", query="联合索引最左前缀")

    assert isinstance(questions, list)
    assert questions and isinstance(questions[0], InterviewQuestion)


def test_exclude_ids_still_works(db_session):
    """排除已问题目必须生效，否则面试会重复出题。"""
    first = _question(content="联合索引最左前缀是什么？")
    second = _question(content="联合索引怎么选列顺序？")
    db_session.add_all([first, second])
    db_session.commit()

    got = search_bank(
        db_session,
        domain="backend",
        query="联合索引",
        exclude_ids={first.id, second.id},
    )

    assert got == []
