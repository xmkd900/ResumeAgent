"""题库检索为空时的降级路径。

历史 bug：search_bank 决策走到 materialize 时，空候选被直接传给
choose_from_bank，抛 "题库没有可用的候选题"，整轮 502、面试停在半途。
端到端实跑（eval/run_e2e_interview.py）复现了这条路径。
"""

from app.models import InterviewSession, User
from app.services import interview_engine as engine
from app.services.interview_context import SearchOutcome
from app.services.interview_director import DirectorDecision


def test_pick_bank_question_falls_back_to_live_question(db_session, monkeypatch):
    user = User(username="fallback_user", password_hash="x")
    db_session.add(user)
    db_session.flush()
    session = InterviewSession(
        user_id=user.id,
        position="后端开发工程师",
        status="ongoing",
        max_questions=12,
        min_questions=1,
        asked_count=3,
        briefing={"version": 1, "domain": "backend"},
        coverage={"competencies": [], "claim_ids": []},
    )
    db_session.add(session)
    db_session.commit()

    monkeypatch.setattr(
        "app.services.interview_engine.search_bank_outcome",
        lambda *args, **kwargs: SearchOutcome(
            questions=[],
            degraded=True,
            competency_missed=True,
            reasons=["能力项在题库中不存在"],
        ),
    )
    decision = DirectorDecision(
        action="search_bank",
        competency="RAG",
        search_query="RAG 召回不准",
        search_competency="RAG与向量检索",
        search_difficulty="mid",
    )

    payload = engine.pick_bank_question(
        db_session, session=session, decision=decision, turns=[]
    )

    assert payload["source"] == "generated"
    assert payload["question_id"] is None
    assert payload["competency"] == "RAG与向量检索"
    assert payload["question"]


def test_pick_bank_question_uses_director_question_when_present(db_session, monkeypatch):
    user = User(username="fallback_user2", password_hash="x")
    db_session.add(user)
    db_session.flush()
    session = InterviewSession(
        user_id=user.id,
        position="后端开发工程师",
        status="ongoing",
        max_questions=12,
        min_questions=1,
        asked_count=1,
        briefing={"version": 1, "domain": "backend"},
        coverage={"competencies": [], "claim_ids": []},
    )
    db_session.add(session)
    db_session.commit()

    monkeypatch.setattr(
        "app.services.interview_engine.search_bank_outcome",
        lambda *args, **kwargs: SearchOutcome(questions=[], degraded=True),
    )
    decision = DirectorDecision(
        action="search_bank",
        competency="MySQL",
        question="你项目里的慢查询是怎么定位的？",
        expected_points=["慢日志", "EXPLAIN"],
    )

    payload = engine.pick_bank_question(
        db_session, session=session, decision=decision, turns=[]
    )

    assert payload["question"] == "你项目里的慢查询是怎么定位的？"
    assert payload["expected_points"] == ["慢日志", "EXPLAIN"]
