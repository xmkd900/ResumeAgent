"""成长闭环：薄弱点沉淀、掌握度公式与练习接口。"""

from datetime import datetime, timedelta

import pytest
from sqlalchemy import select

from app.models import (
    InterviewQuestion,
    InterviewSession,
    InterviewTurn,
    User,
    WeakPoint,
    WeakPointPractice,
)
from app.schemas.interview import JudgementOut
from app.services import growth
from app.services.interview import create_interview
from app.services.interview_director import (
    DirectorDecision,
    EvaluationNarrative,
    OpeningQuestion,
    decide,
)
from app.services.interview_engine import close_session


def _user(db, name: str = "growth_user") -> User:
    user = User(username=name, password_hash="x")
    db.add(user)
    db.commit()
    return user


def _session(db, user: User) -> InterviewSession:
    session = InterviewSession(
        user_id=user.id,
        position="后端开发",
        status="ongoing",
        max_questions=8,
        min_questions=1,
        asked_count=3,
        briefing={"domain": "backend", "position": "后端开发", "claims": []},
        coverage={"competencies": ["MySQL"], "claim_ids": []},
    )
    db.add(session)
    db.commit()
    return session


def _turn(
    session: InterviewSession,
    *,
    index: int = 2,
    competency: str = "MySQL索引",
    score: int = 40,
    answer: str | None = "答了，但只讲了最左前缀。",
    action: str = "ask",
    missing: list[str] | None = None,
) -> InterviewTurn:
    return InterviewTurn(
        session_id=session.id,
        turn_index=index,
        action=action,
        source="resume",
        depth=0,
        competency=competency,
        question=f"{competency} 的原理是什么？",
        answer=answer,
        verdict="bad" if score < 60 else "good",
        score=score,
        judgement={
            "missing_points": missing if missing is not None else ["回表与覆盖索引"],
            "feedback": "只讲了最左前缀。",
            "dimensions": {"coverage": 10, "specificity": 8, "reasoning": 6, "authenticity": 5, "clarity": 6},
        },
    )


def _judge(score: int = 80, verdict: str = "good") -> JudgementOut:
    return JudgementOut(
        verdict=verdict,
        score=score,
        hit_points=["讲清了机制"],
        missing_points=[],
        feedback="讲清楚了。",
        dimensions={"coverage": 20, "specificity": 18, "reasoning": 18, "authenticity": 12, "clarity": 8},
    )


def test_sync_creates_weak_point_from_bad_turn(db_session):
    user = _user(db_session)
    session = _session(db_session, user)
    turn = _turn(session)

    result = growth.sync_from_interview(db_session, session, [turn])
    db_session.commit()

    assert result == {"created": 1, "reopened": 0}
    point = db_session.scalar(select(WeakPoint))
    assert point is not None
    assert point.topic == "MySQL索引"
    assert point.severity == "high"
    assert point.mastery_score == 24  # 40 * 0.6
    assert point.relapse_count == 0
    assert "回表" in (point.last_evidence or "")
    assert point.last_session_id == session.id
    assert point.status == "open"
    assert point.gap_point and "回表" in point.gap_point


def test_sync_ignores_good_and_opening_turns(db_session):
    user = _user(db_session)
    session = _session(db_session, user)
    opening = _turn(session, index=1, competency="自我介绍", score=30, action="open")
    good = _turn(session, index=2, competency="Redis", score=88, missing=[])

    growth.sync_from_interview(db_session, session, [opening, good])
    db_session.commit()

    assert db_session.scalars(select(WeakPoint)).all() == []


def test_relapse_reactivates_and_caps_mastery(db_session):
    user = _user(db_session)
    session = _session(db_session, user)
    existing = WeakPoint(
        user_id=user.id,
        topic="MySQL索引",
        domain="backend",
        source="interview",
        severity="low",
        relapse_count=0,
        mastery_score=95,
        resolved=True,
        related_tags=["MySQL"],
        last_session_id=None,
    )
    db_session.add(existing)
    db_session.commit()

    growth.sync_from_interview(db_session, session, [_turn(session, score=42)])
    db_session.commit()
    db_session.refresh(existing)

    assert existing.relapse_count == 1
    assert existing.resolved is False
    assert existing.severity == "high"  # 取最大
    assert existing.mastery_score == growth.RELAPSE_MASTERY_CAP


def test_same_competency_counts_once_per_session(db_session):
    user = _user(db_session)
    session = _session(db_session, user)
    turns = [
        _turn(session, index=2, score=50),
        _turn(session, index=3, score=35),
    ]

    growth.sync_from_interview(db_session, session, turns)
    db_session.commit()

    rows = db_session.scalars(select(WeakPoint)).all()
    assert len(rows) == 1
    assert rows[0].severity == "high"  # 取更差的那一轮
    assert rows[0].mastery_score == 21  # 35 * 0.6


def test_close_session_sinks_weak_points(monkeypatch, db_session):
    user = _user(db_session)
    session = _session(db_session, user)
    db_session.add(_turn(session))
    db_session.commit()
    monkeypatch.setattr(
        "app.services.interview_engine.write_evaluation",
        lambda **kwargs: EvaluationNarrative(headline="完成", description="总结"),
    )

    close_session(db_session, session, reason="user")
    db_session.commit()

    assert db_session.scalar(select(WeakPoint)) is not None
    assert session.evaluation is not None


def test_submit_practice_updates_mastery_and_logs(monkeypatch, db_session):
    user = _user(db_session)
    point = WeakPoint(
        user_id=user.id,
        topic="MySQL索引",
        domain="backend",
        source="interview",
        severity="high",
        mastery_score=30,
        related_tags=["MySQL"],
    )
    db_session.add(point)
    db_session.commit()

    monkeypatch.setattr("app.services.growth.judge_answer", lambda **kwargs: _judge(80))

    result = growth.submit_practice(
        db_session, user_id=user.id, weak_point_id=point.id, answer="讲了一分钟", question_id=None
    )

    assert result.mastery_before == 30
    assert result.mastery_after == 50  # 30*0.6 + 80*0.4
    assert result.judgement.score == 80
    assert "标记已掌握" not in result.hint

    db_session.refresh(point)
    assert point.practice_count == 1
    record = db_session.scalar(select(WeakPointPractice))
    assert record is not None
    assert record.mastery_after == 50
    assert record.question_id is None
    # 判卷明细要落库：复盘"为什么这题判低了"靠它
    assert record.judgement is not None
    assert record.judgement["verdict"] == "good"


def test_practice_with_bank_question_uses_its_rubric(monkeypatch, db_session):
    user = _user(db_session)
    question = InterviewQuestion(
        domain="backend",
        position="后端开发",
        topic="MySQL",
        competency="MySQL索引",
        question_type="concept",
        difficulty="mid",
        content="联合索引的最左前缀原则是什么？",
        expected_points=["最左前缀", "范围查询后失效"],
        rubric={"must": ["最左前缀"]},
        source="manual",
        status="published",
        version=1,
        tags=["MySQL"],
    )
    db_session.add(question)
    point = WeakPoint(
        user_id=user.id,
        topic="MySQL索引",
        domain="backend",
        source="interview",
        severity="high",
        mastery_score=30,
    )
    db_session.add(point)
    db_session.commit()

    captured: dict = {}

    def fake_judge(**kwargs):
        captured.update(kwargs)
        return _judge(72, "partial")

    monkeypatch.setattr("app.services.growth.judge_answer", fake_judge)

    growth.submit_practice(
        db_session,
        user_id=user.id,
        weak_point_id=point.id,
        answer="从最左列开始匹配。",
        question_id=question.id,
    )

    assert captured["question"] == question.content
    assert captured["expected_points"] == ["最左前缀", "范围查询后失效"]
    assert captured["rubric"] == {"must": ["最左前缀"]}


def test_resolve_sets_mastery_to_100(db_session):
    user = _user(db_session)
    point = WeakPoint(
        user_id=user.id,
        topic="Redis",
        domain="backend",
        source="interview",
        severity="medium",
        mastery_score=55,
    )
    db_session.add(point)
    db_session.commit()

    out = growth.resolve_weak_point(db_session, user_id=user.id, weak_point_id=point.id)

    assert out.mastery_score == 100
    assert out.resolved is True


def test_weak_point_is_owner_scoped(db_session):
    owner = _user(db_session, "owner")
    other = _user(db_session, "other")
    point = WeakPoint(
        user_id=owner.id, topic="JVM", domain="backend", source="interview", severity="low"
    )
    db_session.add(point)
    db_session.commit()

    with pytest.raises(growth.GrowthError) as exc:
        growth.get_owned(db_session, user_id=other.id, weak_point_id=point.id)
    assert exc.value.status_code == 404


def test_build_exercises_prefers_bank_then_falls_back(monkeypatch, db_session):
    user = _user(db_session)
    question = InterviewQuestion(
        domain="backend",
        position="后端开发",
        topic="MySQL",
        competency="MySQL索引",
        question_type="scenario",
        difficulty="mid",
        content="订单列表查询慢，你会怎么设计索引？",
        expected_points=["联合索引", "覆盖索引"],
        rubric={},
        source="manual",
        status="published",
        version=1,
        tags=["MySQL", "索引"],
    )
    db_session.add(question)
    point = WeakPoint(
        user_id=user.id,
        topic="MySQL索引",
        domain="backend",
        source="interview",
        severity="high",
        mastery_score=30,
        related_tags=["MySQL"],
        last_evidence="没讲到：回表与覆盖索引",
    )
    db_session.add(point)
    db_session.commit()

    # 不让单测真的调模型
    monkeypatch.setattr("app.services.growth._generate_content", lambda *a, **k: None)

    out = growth.build_exercises(db_session, user_id=user.id, weak_point_id=point.id)

    assert out.exercises[0].question_id == question.id
    assert out.content.intro
    assert out.content.sources[0].title.startswith("内部题库")
    assert "回表" in " ".join(out.content.intro)


def test_exercises_use_free_question_when_bank_empty(monkeypatch, db_session):
    user = _user(db_session)
    point = WeakPoint(
        user_id=user.id,
        topic="分布式事务",
        domain="backend",
        source="interview",
        severity="medium",
        mastery_score=45,
        related_tags=["事务"],
    )
    db_session.add(point)
    db_session.commit()
    monkeypatch.setattr("app.services.growth._generate_content", lambda *a, **k: None)

    out = growth.build_exercises(db_session, user_id=user.id, weak_point_id=point.id)

    assert out.exercises[0].question_id is None
    assert "三句话" in out.exercises[0].title
    assert out.content.sources[0].title.startswith("薄弱点档案")


# --------------------------------------------------------------------------- #
# API
# --------------------------------------------------------------------------- #
def _auth(client, username: str = "growth_api_user") -> dict:
    password = "pass12345"
    client.post("/api/v1/auth/register", json={"username": username, "password": password})
    token = client.post(
        "/api/v1/auth/login", json={"username": username, "password": password}
    ).json()["access_token"]
    return {"Authorization": f"Bearer {token}"}


def test_api_list_and_resolve(monkeypatch, client, db_session, session_factory):
    headers = _auth(client)
    db = session_factory()
    user = db.scalar(select(User).where(User.username == "growth_api_user"))
    db.add(
        WeakPoint(
            user_id=user.id,
            topic="MySQL索引",
            domain="backend",
            source="interview",
            severity="high",
            mastery_score=30,
            resolved=False,
        )
    )
    db.commit()
    point_id = db.scalar(select(WeakPoint.id))
    db.close()

    listed = client.get("/api/v1/weak-points", headers=headers)
    assert listed.status_code == 200, listed.text
    payload = listed.json()
    assert payload["total"] == 1
    assert payload["stats"]["active"] == 1
    assert payload["items"][0]["topic"] == "MySQL索引"

    resolved = client.post(f"/api/v1/weak-points/{point_id}/resolve", headers=headers)
    assert resolved.status_code == 200
    assert resolved.json()["resolved"] is True
    assert resolved.json()["mastery_score"] == 100


def test_api_practice_returns_mastery_delta(monkeypatch, client, session_factory):
    headers = _auth(client, "growth_api_practice")
    db = session_factory()
    user = db.scalar(select(User).where(User.username == "growth_api_practice"))
    db.add(
        WeakPoint(
            user_id=user.id,
            topic="Redis",
            domain="backend",
            source="interview",
            severity="medium",
            mastery_score=40,
        )
    )
    db.commit()
    point_id = db.scalar(select(WeakPoint.id))
    db.close()

    monkeypatch.setattr("app.services.growth.judge_answer", lambda **kwargs: _judge(90))
    response = client.post(
        f"/api/v1/weak-points/{point_id}/practice",
        headers=headers,
        json={"answer": "穿透是查不存在的数据，用空值缓存或布隆过滤器。"},
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["mastery_before"] == 40
    assert body["mastery_after"] == 60  # 40*0.6 + 90*0.4
    assert body["judgement"]["verdict"] == "good"


def test_api_exercises_without_content_skips_model(monkeypatch, client, session_factory):
    """列表预取必须走 with_content=false：不调模型，仍返回可点的练习题。"""
    headers = _auth(client, "growth_api_exercise")
    db = session_factory()
    user = db.scalar(select(User).where(User.username == "growth_api_exercise"))
    question = InterviewQuestion(
        domain="backend",
        position="后端开发",
        topic="Redis",
        competency="Redis",
        question_type="concept",
        difficulty="mid",
        content="缓存穿透怎么处理？",
        expected_points=["空值缓存", "布隆过滤器"],
        rubric={},
        source="manual",
        status="published",
        version=1,
        tags=["Redis"],
    )
    db.add(question)
    point = WeakPoint(
        user_id=user.id,
        topic="Redis",
        domain="backend",
        source="interview",
        severity="medium",
        mastery_score=35,
        related_tags=["Redis"],
    )
    db.add(point)
    db.commit()
    point_id = point.id
    db.close()

    def boom(*args, **kwargs):
        raise AssertionError("with_content=false 不应调用模型")

    monkeypatch.setattr("app.services.growth._generate_content", boom)

    response = client.get(
        f"/api/v1/weak-points/{point_id}/exercises",
        params={"with_content": "false"},
        headers=headers,
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["exercises"][0]["question_id"] == question.id
    assert body["content"]["intro"]


def test_backfill_mode_does_not_count_relapse(db_session):
    """回填只补缺失：已有行不能被脚本改成"又犯了一次"。"""
    user = _user(db_session)
    session = _session(db_session, user)
    existing = WeakPoint(
        user_id=user.id,
        topic="MySQL索引",
        domain="backend",
        source="interview",
        severity="high",
        relapse_count=2,
        mastery_score=85,
        resolved=True,
        last_session_id=None,
    )
    db_session.add(existing)
    db_session.commit()

    result = growth.sync_from_interview(
        db_session, session, [_turn(session)], count_relapse=False
    )
    db_session.commit()
    db_session.refresh(existing)

    assert result == {"created": 0, "reopened": 0}
    assert existing.relapse_count == 2
    assert existing.mastery_score == 85
    assert existing.resolved is True


# --------------------------------------------------------------------------- #
# v2：缺口修复与间隔复查
# --------------------------------------------------------------------------- #
def _judge_gap(status: str = "covered", score: int = 80) -> JudgementOut:
    return JudgementOut(
        verdict="good" if status == "covered" else "partial",
        score=score,
        hit_points=["回表与覆盖索引"] if status == "covered" else [],
        partial_points=[] if status == "covered" else ["回表与覆盖索引"],
        missing_points=[] if status in {"covered", "partial"} else ["回表与覆盖索引"],
        feedback="只判缺口那一条。",
        point_results=[
            {
                "id": 1,
                "point": "回表与覆盖索引",
                "status": status,
                "quote": "覆盖索引可以避免回表",
                "verified": True,
                "note": "",
            }
        ],
    )


def _gap_point(db, user, **kwargs) -> WeakPoint:
    defaults = {
        "user_id": user.id,
        "topic": "MySQL索引",
        "domain": "backend",
        "source": "interview",
        "severity": "high",
        "mastery_score": 30,
        "gap_point": "回表与覆盖索引",
        "status": "open",
    }
    defaults.update(kwargs)
    point = WeakPoint(**defaults)
    db.add(point)
    db.commit()
    db.refresh(point)
    return point


def test_queue_splits_open_due_and_future(db_session):
    user = _user(db_session)
    now = datetime.now()
    _gap_point(db_session, user, topic="A", status="open")
    _gap_point(
        db_session, user, topic="B", status="fixed", review_stage=1,
        next_review_at=now - timedelta(hours=1),
    )
    _gap_point(
        db_session, user, topic="C", status="fixed", review_stage=2,
        next_review_at=now + timedelta(days=2),
    )
    _gap_point(db_session, user, topic="D", status="resolved", resolved=True)

    queue = growth.build_queue(db_session, user_id=user.id)

    assert queue.stats.open == 1
    assert queue.stats.due == 1
    assert queue.stats.resolved == 1
    assert [item.topic for item in queue.fix] == ["A"]
    assert [item.topic for item in queue.review] == ["B"]
    assert queue.next_review_at is not None


def test_queue_exposes_scheduled_items_that_are_not_due_yet(db_session):
    """已修复但未到期：不在今日队列，但必须能查到，否则前端没有入口。

    这是修复过的缺陷：复查通过后 next_review_at 被推到数天后，
    该条目同时从 fix 与 review 里消失，用户想再练一遍时找不到任何入口。
    """
    user = _user(db_session)
    now = datetime.now()
    _gap_point(db_session, user, topic="A", status="open")
    _gap_point(
        db_session,
        user,
        topic="未来复查",
        status="fixed",
        review_stage=2,
        next_review_at=now + timedelta(days=3),
    )
    _gap_point(
        db_session,
        user,
        topic="今天到期",
        status="fixed",
        review_stage=1,
        next_review_at=now - timedelta(hours=2),
    )

    queue = growth.build_queue(db_session, user_id=user.id)

    assert [item.topic for item in queue.review] == ["今天到期"]
    assert [item.topic for item in queue.scheduled] == ["未来复查"]
    assert queue.stats.scheduled == 1
    # 已排期不占用「今日待办」计数
    assert queue.stats.due == 1
    assert queue.stats.open == 1


def test_queue_scheduled_sorted_by_next_review(db_session):
    user = _user(db_session)
    now = datetime.now()
    for topic, days in (("较晚", 9), ("最近", 1), ("居中", 4)):
        _gap_point(
            db_session,
            user,
            topic=topic,
            status="fixed",
            review_stage=1,
            next_review_at=now + timedelta(days=days),
        )

    queue = growth.build_queue(db_session, user_id=user.id)

    assert [item.topic for item in queue.scheduled] == ["最近", "居中", "较晚"]
    # next_review_at 体现的是最近一次，不是随便一条
    assert queue.next_review_at is not None


def test_fix_covered_moves_to_fixed_and_schedules_review(monkeypatch, db_session):
    user = _user(db_session)
    point = _gap_point(db_session, user)
    monkeypatch.setattr("app.services.growth.judge_answer", lambda **kwargs: _judge_gap("covered"))

    result = growth.submit_fix(
        db_session, user_id=user.id, weak_point_id=point.id,
        answer="覆盖索引把要查的列也放进索引，不需要再回聚簇索引取数。",
    )

    assert result.gap_covered is True
    assert result.weak_point.status == "fixed"
    assert result.weak_point.review_stage == 1
    assert result.weak_point.next_review_at is not None
    assert "1 天后" in result.message

    record = db_session.scalar(
        select(WeakPointPractice).order_by(WeakPointPractice.id.desc())
    )
    assert record.kind == "fix"
    assert record.gap_covered is True
    assert record.stage_after == 1


def test_fix_failed_stays_open(monkeypatch, db_session):
    user = _user(db_session)
    point = _gap_point(db_session, user)
    monkeypatch.setattr("app.services.growth.judge_answer", lambda **kwargs: _judge_gap("missing", 30))

    result = growth.submit_fix(
        db_session, user_id=user.id, weak_point_id=point.id, answer="不太清楚。"
    )

    assert result.gap_covered is False
    assert result.weak_point.status == "open"
    assert result.weak_point.next_review_at is None
    record = db_session.scalar(
        select(WeakPointPractice).order_by(WeakPointPractice.id.desc())
    )
    assert record.kind == "fix"
    assert record.gap_covered is False


def test_fix_rejects_already_fixed_point(monkeypatch, db_session):
    user = _user(db_session)
    point = _gap_point(db_session, user, status="fixed", review_stage=1)
    monkeypatch.setattr("app.services.growth.judge_answer", lambda **kwargs: _judge_gap("covered"))

    with pytest.raises(growth.GrowthError) as exc:
        growth.submit_fix(db_session, user_id=user.id, weak_point_id=point.id, answer="再补一次")
    assert exc.value.status_code == 409


def test_review_pass_advances_stage(monkeypatch, db_session):
    user = _user(db_session)
    point = _gap_point(
        db_session, user,
        status="fixed", review_stage=1, next_review_at=datetime.now() - timedelta(days=1),
    )
    monkeypatch.setattr("app.services.growth.judge_answer", lambda **kwargs: _judge_gap("covered"))

    result = growth.submit_review(
        db_session, user_id=user.id, weak_point_id=point.id,
        answer="覆盖索引就是索引里包含查询需要的列，避免回表。",
    )

    assert result.gap_covered is True
    assert result.weak_point.review_stage == 2
    assert result.weak_point.status == "fixed"
    assert result.weak_point.next_review_at is not None
    assert "3 天后" in result.message


def test_review_fail_resets_to_open(monkeypatch, db_session):
    user = _user(db_session)
    point = _gap_point(
        db_session, user,
        status="fixed", review_stage=3, next_review_at=datetime.now() - timedelta(days=1),
    )
    monkeypatch.setattr("app.services.growth.judge_answer", lambda **kwargs: _judge_gap("missing", 20))

    result = growth.submit_review(
        db_session, user_id=user.id, weak_point_id=point.id, answer="忘了。"
    )

    assert result.gap_covered is False
    assert result.weak_point.status == "open"
    assert result.weak_point.review_stage == 1
    assert "回到待修复" in result.message


def test_review_last_stage_resolves(monkeypatch, db_session):
    user = _user(db_session)
    point = _gap_point(
        db_session, user,
        status="fixed", review_stage=5, interval_days=30, ease_factor=2.5,
        next_review_at=datetime.now() - timedelta(days=1),
    )
    monkeypatch.setattr("app.services.growth.judge_answer", lambda **kwargs: _judge_gap("covered"))

    result = growth.submit_review(
        db_session, user_id=user.id, weak_point_id=point.id, answer="讲清楚了。"
    )

    assert result.weak_point.resolved is True
    assert result.weak_point.status == "resolved"
    assert result.weak_point.next_review_at is None
    assert "已掌握" in result.message


def test_gap_card_returns_source_and_review_preview(monkeypatch, db_session):
    user = _user(db_session)
    session = _session(db_session, user)
    turn = _turn(session, index=2)
    db_session.add(turn)
    db_session.commit()
    point = _gap_point(
        db_session, user, source_turn_id=turn.id, gap_quote="只讲了最左前缀"
    )

    class FakeResponse:
        content = (
            '{"suggestion": "补一句：覆盖索引把查询列放进索引，避免回表。",'
            ' "question": "换个场景：订单列表查询变慢，你会怎么设计索引？"}'
        )

    monkeypatch.setattr("app.services.growth.chat", lambda *a, **k: FakeResponse())

    card = growth.build_gap_card(db_session, user_id=user.id, weak_point_id=point.id)

    assert card.source.question == turn.question
    assert card.source.answer == turn.answer
    assert card.source.quote == "只讲了最左前缀"
    assert "覆盖索引" in card.suggestion
    assert card.review_question is not None
    assert "索引" in card.review_question.title


def test_gap_suggestion_falls_back_when_model_fails(monkeypatch, db_session):
    user = _user(db_session)
    point = _gap_point(db_session, user)

    def boom(*args, **kwargs):
        raise growth.LLMError("region blocked")

    monkeypatch.setattr("app.services.growth.chat", boom)

    suggestion = growth._gap_suggestion(db_session, point)

    assert "回表与覆盖索引" in suggestion
    assert "补法" in suggestion


def test_pick_review_question_prefers_scenario_and_skips_recent(monkeypatch, db_session):
    user = _user(db_session)
    point = _gap_point(db_session, user)

    def _q(qid: int, qtype: str, difficulty: str = "mid") -> InterviewQuestion:
        return InterviewQuestion(
            id=qid,
            domain="backend",
            position="后端开发",
            topic="MySQL",
            competency="MySQL索引",
            question_type=qtype,
            difficulty=difficulty,
            content=f"题目 {qid}",
            expected_points=["覆盖索引"],
            rubric={},
            source="manual",
            status="published",
            version=1,
            tags=["MySQL"],
        )

    db_session.add_all([_q(101, "concept"), _q(102, "scenario"), _q(103, "scenario")])
    db_session.add(
        WeakPointPractice(
            user_id=user.id,
            weak_point_id=point.id,
            kind="review",
            question_id=102,
            question="最近做过",
            answer="答",
            verdict="partial",
            score=60,
            mastery_before=30,
            mastery_after=30,
        )
    )
    db_session.commit()

    # 让 related_questions 能找到它们
    monkeypatch.setattr(
        "app.services.growth._related_questions",
        lambda db, **kwargs: db_session.scalars(
            select(InterviewQuestion).order_by(InterviewQuestion.id)
        ).all(),
    )

    candidate = growth._pick_review_question(db_session, point)

    assert candidate is not None
    assert candidate.id == 103  # 102 最近做过，101 是 concept，103 是未做过的 scenario


def test_sm2_interval_grows_and_ease_drops(monkeypatch, db_session):
    user = _user(db_session)
    point = _gap_point(
        db_session, user,
        status="fixed", review_stage=2, interval_days=3, ease_factor=2.5,
        next_review_at=datetime.now() - timedelta(days=1),
    )
    monkeypatch.setattr("app.services.growth.judge_answer", lambda **kwargs: _judge_gap("covered", 90))

    passed = growth.submit_review(
        db_session, user_id=user.id, weak_point_id=point.id, answer="讲清了。"
    )
    # ceil(3 × 2.5) = 8，q=5 时 ease 升到 2.6
    assert passed.weak_point.interval_days == 8
    assert passed.weak_point.review_stage == 3
    assert passed.weak_point.ease_factor == 2.6

    failed = _gap_point(
        db_session, user, topic="Redis", status="fixed", review_stage=2,
        interval_days=3, ease_factor=2.5,
        next_review_at=datetime.now() - timedelta(days=1),
    )
    monkeypatch.setattr("app.services.growth.judge_answer", lambda **kwargs: _judge_gap("missing", 20))
    result = growth.submit_review(
        db_session, user_id=user.id, weak_point_id=failed.id, answer="忘了。"
    )
    assert result.weak_point.status == "open"
    assert result.weak_point.ease_factor == 1.96


def test_due_weak_points_only_returns_due_fixed(db_session):
    user = _user(db_session)
    now = datetime.now()
    _gap_point(db_session, user, topic="到期", status="fixed", next_review_at=now - timedelta(hours=1))
    _gap_point(db_session, user, topic="未到期", status="fixed", next_review_at=now + timedelta(days=2))
    _gap_point(db_session, user, topic="待修复", status="open")

    due = growth.due_weak_points(db_session, user_id=user.id)

    assert [item.topic for item in due] == ["到期"]


def test_apply_interview_reviews_advances_stage(db_session):
    user = _user(db_session)
    session = _session(db_session, user)
    point = _gap_point(
        db_session, user,
        status="fixed", review_stage=1, interval_days=1, ease_factor=2.5,
        next_review_at=datetime.now() - timedelta(days=1),
    )
    turn = _turn(session, index=2)
    turn.review_weak_point_id = point.id
    turn.score = 88
    turn.judgement = {
        "point_results": [
            {
                "id": 1,
                "point": point.gap_point,
                "status": "covered",
                "quote": "覆盖索引避免回表",
                "verified": True,
                "note": "",
            }
        ]
    }
    db_session.add(turn)
    db_session.commit()

    changed = growth.apply_interview_reviews(db_session, session, [turn])
    db_session.commit()
    db_session.refresh(point)

    assert changed == 1
    assert point.review_stage == 2
    assert point.status == "fixed"


def test_director_prompt_includes_due_weak_points(monkeypatch):
    briefing = {
        "position": "后端开发",
        "jd_requirements": [],
        "claims": [],
        "catalog": [],
        "due_weak_points": [
            {"weak_point_id": 7, "topic": "MySQL索引", "gap_point": "回表与覆盖索引", "stage": 2}
        ],
    }
    prompts: list[str] = []

    def fake_call_json(**kwargs):
        prompts.append(kwargs["user"])
        return DirectorDecision(action="ask", question="聊聊索引？", competency="MySQL索引")

    monkeypatch.setattr("app.services.interview_director._call_json", fake_call_json)

    decide(
        briefing=briefing,
        turns=[],
        asked_count=3,
        min_questions=1,
        max_questions=8,
    )

    assert "【到期复查】" in prompts[0]
    assert "回表与覆盖索引" in prompts[0]


def test_create_interview_injects_due_weak_points(monkeypatch, db_session):
    user = _user(db_session)
    db_session.add(
        InterviewQuestion(
            domain="backend",
            position="后端开发",
            topic="MySQL",
            competency="MySQL",
            question_type="concept",
            difficulty="mid",
            content="索引是什么？",
            expected_points=["B+树"],
            rubric={},
            source="manual",
            status="published",
            version=1,
            tags=["MySQL"],
        )
    )
    db_session.commit()
    point = _gap_point(
        db_session, user,
        status="fixed", review_stage=2, interval_days=3,
        next_review_at=datetime.now() - timedelta(hours=1),
    )
    monkeypatch.setattr(
        "app.services.interview.build_briefing",
        lambda **kwargs: (
            {
                "version": 1,
                "domain": "backend",
                "position": "后端开发",
                "jd_requirements": [],
                "catalog": [],
                "claims": [],
                "resume_excerpt": "",
            },
            OpeningQuestion(question="先介绍一下你自己。", competency="自我介绍"),
        ),
    )

    detail = create_interview(
        db_session, user_id=user.id, position="后端开发", resume_id=None, jd_text=None
    )

    session = db_session.get(InterviewSession, detail.id)
    due = session.briefing["due_weak_points"]
    assert due[0]["weak_point_id"] == point.id
    assert due[0]["gap_point"] == point.gap_point


def test_pick_review_question_rejects_unrelated_topic(monkeypatch, db_session):
    """同能力项但完全不考这条缺口：宁可没有题（走改写），也不要随便抓一道。"""
    user = _user(db_session)
    point = _gap_point(
        db_session, user,
        gap_point="事务方法要由代理调用，边界放在 service 层",
        source_turn_id=None,
    )
    unrelated = InterviewQuestion(
        id=201,
        domain="backend",
        position="后端开发",
        topic="事务",
        competency="事务",
        question_type="scenario",
        difficulty="mid",
        content="跨服务下单扣库存，如何保证最终一致？",
        expected_points=["最终一致", "补偿"],
        rubric={},
        source="manual",
        status="published",
        version=1,
        tags=["事务"],
    )
    db_session.add(unrelated)
    db_session.commit()
    monkeypatch.setattr(
        "app.services.growth._related_questions",
        lambda db, **kwargs: [unrelated],
    )

    candidate = growth._pick_review_question(db_session, point)

    assert candidate is None


def test_sync_skips_interview_review_turns(db_session):
    """面试里的复查轮不应再被当成"新暴露"沉淀一次。"""
    user = _user(db_session)
    session = _session(db_session, user)
    point = _gap_point(db_session, user, status="fixed", review_stage=1)
    turn = _turn(session, score=30)
    turn.review_weak_point_id = point.id

    result = growth.sync_from_interview(db_session, session, [turn])
    db_session.commit()

    assert result == {"created": 0, "reopened": 0}


# --------------------------------------------------------------------------- #
# 题面一致性：页面看到的题必须就是判卷用的题
# --------------------------------------------------------------------------- #
class _FakeReply:
    def __init__(self, content: str) -> None:
        self.content = content


def test_gap_card_pins_review_question_across_requests(monkeypatch, db_session):
    """两次取缺口卡必须是同一道题；改写只应发生一次。"""
    user = _user(db_session)
    session = _session(db_session, user)
    turn = _turn(session, index=2)
    db_session.add(turn)
    db_session.commit()
    point = _gap_point(db_session, user, source_turn_id=turn.id)

    calls: list[str] = []

    def fake_chat(messages, **kwargs):
        calls.append(str(messages))
        return _FakeReply(
            '{"suggestion": "补一句：事务方法由代理调用，边界放 service 层。",'
            ' "question": "换个场景：订单系统里事务为什么没生效？"}'
        )

    monkeypatch.setattr("app.services.growth.chat", fake_chat)
    monkeypatch.setattr(
        "app.services.growth._related_questions", lambda db, **kwargs: []
    )

    first = growth.build_gap_card(db_session, user_id=user.id, weak_point_id=point.id)
    second = growth.build_gap_card(db_session, user_id=user.id, weak_point_id=point.id)

    assert first.review_question is not None
    assert first.review_question.title == second.review_question.title
    assert first.review_question.origin == "rewritten"
    # 改写只调了一次模型：第二次直接复用已锁定的题面
    assert sum("改写成一个" in item for item in calls) == 1


def test_submit_review_judges_the_pinned_question(monkeypatch, db_session):
    """提交复查时判卷用的题面，必须等于卡片上显示的题面。"""
    user = _user(db_session)
    session = _session(db_session, user)
    turn = _turn(session, index=2)
    db_session.add(turn)
    db_session.commit()
    point = _gap_point(
        db_session,
        user,
        source_turn_id=turn.id,
        status="fixed",
        review_stage=1,
        interval_days=1,
        next_review_at=datetime.now() - timedelta(days=1),
    )

    monkeypatch.setattr(
        "app.services.growth.chat",
        lambda messages, **kwargs: _FakeReply(
            '{"suggestion": "补一句：边界放 service 层。",'
            ' "question": "换个场景：下单接口里事务为什么没回滚？"}'
        ),
    )
    monkeypatch.setattr(
        "app.services.growth._related_questions", lambda db, **kwargs: []
    )

    card = growth.build_gap_card(db_session, user_id=user.id, weak_point_id=point.id)
    captured: dict = {}

    def fake_judge(**kwargs):
        captured.update(kwargs)
        return _judge_gap("covered")

    monkeypatch.setattr("app.services.growth.judge_answer", fake_judge)

    growth.submit_review(
        db_session, user_id=user.id, weak_point_id=point.id, answer="因为自调用没走代理。"
    )

    assert captured["question"] == card.review_question.title


def test_fix_prompt_matches_judged_question(monkeypatch, db_session):
    """Fix 的判卷题面必须等于页面展示的 fix_prompt。"""
    user = _user(db_session)
    session = _session(db_session, user)
    turn = _turn(session, index=2)
    db_session.add(turn)
    db_session.commit()
    point = _gap_point(db_session, user, source_turn_id=turn.id)

    monkeypatch.setattr(
        "app.services.growth.chat",
        lambda messages, **kwargs: _FakeReply('{"suggestion": "补一句：覆盖索引。"}'),
    )
    monkeypatch.setattr(
        "app.services.growth._related_questions", lambda db, **kwargs: []
    )

    card = growth.build_gap_card(db_session, user_id=user.id, weak_point_id=point.id)
    captured: dict = {}

    def fake_judge(**kwargs):
        captured.update(kwargs)
        return _judge_gap("covered")

    monkeypatch.setattr("app.services.growth.judge_answer", fake_judge)

    growth.submit_fix(
        db_session, user_id=user.id, weak_point_id=point.id, answer="覆盖索引不回表。"
    )

    assert captured["question"] == card.fix_prompt
    assert turn.question in card.fix_prompt


def test_review_falls_back_to_shared_prompt(monkeypatch, db_session):
    """题库无题且无法改写时，页面与判卷都用同一句兜底题面。"""
    user = _user(db_session)
    point = _gap_point(
        db_session,
        user,
        source_turn_id=None,
        status="fixed",
        review_stage=1,
        interval_days=1,
        next_review_at=datetime.now() - timedelta(days=1),
    )

    monkeypatch.setattr(
        "app.services.growth.chat",
        lambda messages, **kwargs: _FakeReply('{"suggestion": "补一句：覆盖索引。"}'),
    )
    monkeypatch.setattr(
        "app.services.growth._related_questions", lambda db, **kwargs: []
    )

    card = growth.build_gap_card(db_session, user_id=user.id, weak_point_id=point.id)
    assert card.review_question is not None
    assert card.review_question.origin == "fallback"

    captured: dict = {}

    def fake_judge(**kwargs):
        captured.update(kwargs)
        return _judge_gap("partial", 55)

    monkeypatch.setattr("app.services.growth.judge_answer", fake_judge)

    growth.submit_review(
        db_session, user_id=user.id, weak_point_id=point.id, answer="大概是索引吧。"
    )

    assert captured["question"] == card.review_question.title


def _question(db, topic: str, content: str) -> InterviewQuestion:
    """建一道已发布题库题，供复查/复用相关的用例共用来。"""
    question = InterviewQuestion(
        domain="backend",
        position="后端开发",
        topic=topic,
        competency=topic,
        question_type="concept",
        difficulty="mid",
        content=content,
        expected_points=["要点一"],
        rubric={},
        source="manual",
        status="published",
        version=1,
        tags=[topic],
    )
    db.add(question)
    db.commit()
    db.refresh(question)
    return question


def test_review_clears_pinned_question_after_submit(monkeypatch, db_session):
    """复查完成后要解绑，下次复查重新选题（并排除刚做过的）。"""
    user = _user(db_session)
    point = _gap_point(
        db_session,
        user,
        status="fixed",
        review_stage=1,
        interval_days=1,
        next_review_at=datetime.now() - timedelta(days=1),
    )
    point.pending_review_question_text = "锁定的旧题"
    db_session.commit()
    monkeypatch.setattr(
        "app.services.growth.judge_answer", lambda **kwargs: _judge_gap("covered")
    )
    monkeypatch.setattr(
        "app.services.growth._related_questions", lambda db, **kwargs: []
    )

    growth.submit_review(
        db_session, user_id=user.id, weak_point_id=point.id, answer="讲清了。"
    )

    db_session.refresh(point)
    assert point.pending_review_question_id is None
    assert point.pending_review_question_text is None


def test_relearn_after_review_reuses_last_question(monkeypatch, db_session):
    """复查通过后再点「再练一次」，应回到刚做过的那道题，而不是重新随机挑。

    缺陷背景：submit_review 会清空 pending 锁定（避免下次到期还问同一题），
    但用户复查完往往想立刻再练一遍。如果这时重新选题，每次点开题目都不一样，
    且与他刚答过的那道脱节。改为优先复用最近一次复查用过的题库题。
    """
    user = _user(db_session)
    question = _question(db_session, "MySQL", "覆盖索引为什么能避免回表？")
    point = _gap_point(
        db_session,
        user,
        status="fixed",
        review_stage=1,
        interval_days=1,
        next_review_at=datetime.now() - timedelta(days=1),
    )
    db_session.add(
        WeakPointPractice(
            user_id=user.id,
            weak_point_id=point.id,
            kind="review",
            question_id=question.id,
            question="覆盖索引为什么能避免回表？",
            answer="因为要查的列都在索引里。",
            verdict="good",
            score=85,
            mastery_before=30,
            mastery_after=30,
            judgement={},
            gap_covered=True,
            stage_before=1,
            stage_after=2,
        )
    )
    db_session.commit()

    # 不让随机选题生效，确保结果只可能来自"复用上次"
    monkeypatch.setattr(
        "app.services.growth._pick_review_question",
        lambda *args, **kwargs: None,
    )

    candidate = growth._resolve_review_question(db_session, point)

    assert candidate is not None
    assert candidate.id == question.id


def test_relearn_falls_back_when_last_question_retired(monkeypatch, db_session):
    """上次那题已下线时不能复用，应让调用方重新挑。"""
    user = _user(db_session)
    question = _question(db_session, "MySQL", "已下线的题")
    question.status = "retired"
    db_session.commit()
    point = _gap_point(db_session, user, status="fixed", review_stage=1)
    db_session.add(
        WeakPointPractice(
            user_id=user.id,
            weak_point_id=point.id,
            kind="review",
            question_id=question.id,
            question="已下线的题",
            answer="答",
            verdict="good",
            score=80,
            mastery_before=30,
            mastery_after=30,
            judgement={},
            gap_covered=True,
            stage_before=1,
            stage_after=2,
        )
    )
    db_session.commit()

    assert growth._last_reviewed_candidate(db_session, point) is None


def test_relearn_ignores_non_review_practice(db_session):
    """只认 review 记录：练习（practice）用过的题不该被当成复查题复用。"""
    user = _user(db_session)
    question = _question(db_session, "MySQL", "练习题")
    point = _gap_point(db_session, user, status="fixed", review_stage=1)
    db_session.add(
        WeakPointPractice(
            user_id=user.id,
            weak_point_id=point.id,
            kind="practice",
            question_id=question.id,
            question="练习题",
            answer="答",
            verdict="good",
            score=80,
            mastery_before=30,
            mastery_after=35,
            judgement={},
        )
    )
    db_session.commit()

    assert growth._last_reviewed_candidate(db_session, point) is None
