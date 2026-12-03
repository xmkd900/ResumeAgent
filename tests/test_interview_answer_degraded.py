"""判卷成功、出题失败时的事务边界。

历史现象：整轮一个事务，director 失败会把已经 flush 的判卷一起 rollback，
用户看到"提交失败"，重试时又回到同一道题；而判分其实已经算过。
"""

from app.models import InterviewSession, InterviewTurn, User
from app.services import interview as interview_service
from app.services import interview_engine as engine

BRIEFING = {
    "version": 1,
    "domain": "backend",
    "position": "后端开发",
    "jd_requirements": [],
    "catalog": [],
    "claims": [],
    "resume_excerpt": "",
}


def _seed(db) -> InterviewSession:
    user = User(username="degraded_user", password_hash="x")
    db.add(user)
    db.commit()

    session = InterviewSession(
        user_id=user.id,
        position="后端开发",
        status="ongoing",
        max_questions=10,
        min_questions=1,
        asked_count=1,
        briefing=dict(BRIEFING),
        coverage={"competencies": [], "claim_ids": []},
    )
    db.add(session)
    db.flush()
    db.add(
        InterviewTurn(
            session_id=session.id,
            turn_index=1,
            action="open",
            source="generated",
            depth=0,
            competency="项目深度",
            question="先讲讲你的项目。",
            expected_points=["背景"],
            rubric={},
        )
    )
    db.commit()
    db.refresh(session)
    return session


def test_stream_answer_keeps_judgement_when_next_question_fails(monkeypatch, db_session):
    session = _seed(db_session)

    def fake_events(db, session_id, answer):
        pending = engine.pending_turn(engine.turns_of(db, session_id))
        pending.answer = answer
        pending.judgement = {
            "verdict": "good",
            "score": 90,
            "hit_points": ["背景"],
            "missing_points": [],
            "followup_hint": "",
            "feedback": "清楚",
        }
        pending.verdict = "good"
        pending.score = 90
        db.flush()
        yield ("custom", {"node": "judge", "status": "done"})
        raise RuntimeError("director down")

    monkeypatch.setattr(interview_service, "stream_answer_events", fake_events)

    events = list(interview_service.stream_answer(db_session, session, "我负责订单模块。"))

    assert events[-1]["event"] == "result"
    data = events[-1]["data"]
    assert data["degraded"] is True
    assert data["judgement"]["score"] == 90
    assert data["next_question"] is None

    # 判卷已提交：重连/刷新后不应消失
    db_session.commit()
    turns = engine.turns_of(db_session, session.id)
    assert turns[0].answer == "我负责订单模块。"
    assert turns[0].verdict == "good"


def test_stream_answer_rolls_back_when_judge_itself_fails(monkeypatch, db_session):
    session = _seed(db_session)

    def fake_events(db, session_id, answer):
        yield ("custom", {"node": "judge", "status": "start"})
        raise RuntimeError("judge down")

    monkeypatch.setattr(interview_service, "stream_answer_events", fake_events)

    events = list(interview_service.stream_answer(db_session, session, "答"))

    assert events[-1]["event"] == "error"
    turns = engine.turns_of(db_session, session.id)
    assert turns[0].answer is None  # 判卷没成功，answer 不应留下


def test_judge_failure_does_not_reuse_previous_judgement(monkeypatch, db_session):
    """判卷失败时，不能把上一轮的历史判分当成本轮结果返回。"""
    session = _seed(db_session)
    turns = engine.turns_of(db_session, session.id)
    turns[0].answer = "上一轮的回答"
    turns[0].verdict = "good"
    turns[0].score = 88
    turns[0].judgement = {
        "verdict": "good",
        "score": 88,
        "hit_points": [],
        "missing_points": [],
    }
    db_session.add(
        InterviewTurn(
            session_id=session.id,
            turn_index=2,
            action="ask",
            source="generated",
            depth=0,
            competency="项目深度",
            question="第二题？",
            expected_points=["背景"],
            rubric={},
        )
    )
    db_session.commit()

    def fake_events(db, session_id, answer):
        yield ("custom", {"node": "judge", "status": "start"})
        raise RuntimeError("judge down")

    monkeypatch.setattr(interview_service, "stream_answer_events", fake_events)

    events = list(interview_service.stream_answer(db_session, session, "新回答"))

    assert events[-1]["event"] == "error"
    latest = engine.turns_of(db_session, session.id)[-1]
    assert latest.turn_index == 2
    assert latest.answer is None
