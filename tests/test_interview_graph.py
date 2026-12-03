import pytest
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command

from app.models import InterviewSession, InterviewTurn, User
from app.schemas.interview import JudgementOut
from app.services import interview_graph
from app.services.interview_director import DirectorDecision, EvaluationNarrative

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
    user = User(username="graph_user", password_hash="x")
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


def _config(db, session: InterviewSession) -> dict:
    return {"configurable": {"thread_id": str(session.id), "db": db}}


def _judge() -> JudgementOut:
    return JudgementOut(
        verdict="good",
        score=90,
        hit_points=["背景"],
        missing_points=[],
        followup_hint="",
        feedback="清楚",
    )


def test_graph_stops_at_interrupt(db_session):
    session = _seed(db_session)
    graph = interview_graph.build_graph(InMemorySaver())

    result = graph.invoke({"session_id": session.id}, _config(db_session, session))

    assert "__interrupt__" in result
    # 只是停在等待回答，不应该凭空多出一题
    assert len(interview_graph.engine.turns_of(db_session, session.id)) == 1


def test_graph_resume_judges_and_asks_next(monkeypatch, db_session):
    session = _seed(db_session)
    graph = interview_graph.build_graph(InMemorySaver())
    config = _config(db_session, session)
    graph.invoke({"session_id": session.id}, config)

    monkeypatch.setattr(interview_graph, "judge_answer", lambda **kwargs: _judge())
    monkeypatch.setattr(
        interview_graph,
        "decide",
        lambda **kwargs: DirectorDecision(
            action="ask",
            question="你在这个项目里具体负责哪一块？",
            competency="项目深度",
        ),
    )

    result = graph.invoke(Command(resume={"answer": "我负责订单模块。"}), config)

    turns = interview_graph.engine.turns_of(db_session, session.id)
    assert len(turns) == 2
    assert turns[0].answer == "我负责订单模块。"
    assert turns[0].verdict == "good"
    assert turns[1].question == "你在这个项目里具体负责哪一块？"
    assert "__interrupt__" in result  # 问完又停住等下一条回答


def test_graph_finish_closes_session(monkeypatch, db_session):
    session = _seed(db_session)
    graph = interview_graph.build_graph(InMemorySaver())
    config = _config(db_session, session)
    graph.invoke({"session_id": session.id}, config)

    monkeypatch.setattr(interview_graph, "judge_answer", lambda **kwargs: _judge())
    monkeypatch.setattr(
        interview_graph,
        "decide",
        lambda **kwargs: DirectorDecision(action="finish", reason="问透了"),
    )
    monkeypatch.setattr(
        "app.services.interview_engine.write_evaluation",
        lambda **kwargs: EvaluationNarrative(headline="完成", description="总结"),
    )

    result = graph.invoke(Command(resume={"answer": "回答"}), config)
    db_session.commit()

    db_session.refresh(session)
    assert result["finished"] is True
    assert session.status == "finished"
    assert session.evaluation is not None


def test_graph_fallback_without_checkpoint(monkeypatch, db_session):
    """checkpoint 丢了的场景：带 answer 以初始状态执行，仍能继续。"""
    session = _seed(db_session)
    monkeypatch.setattr(interview_graph, "judge_answer", lambda **kwargs: _judge())
    monkeypatch.setattr(
        interview_graph,
        "decide",
        lambda **kwargs: DirectorDecision(
            action="ask", question="为什么选这个方案？", competency="选型"
        ),
    )

    interview_graph.resume_with_answer(db_session, session.id, "我用了 Redis。")

    turns = interview_graph.engine.turns_of(db_session, session.id)
    assert len(turns) == 2
    assert turns[1].question == "为什么选这个方案？"


def test_graph_pause_keeps_checkpoint(monkeypatch, db_session):
    """暂停只改业务状态；图仍在原处，继续后能直接恢复。"""
    session = _seed(db_session)
    graph = interview_graph.build_graph(InMemorySaver())
    config = _config(db_session, session)
    graph.invoke({"session_id": session.id}, config)

    session.status = "paused"
    db_session.commit()

    monkeypatch.setattr(interview_graph, "judge_answer", lambda **kwargs: _judge())
    monkeypatch.setattr(
        interview_graph,
        "decide",
        lambda **kwargs: DirectorDecision(
            action="followup", question="具体是哪一个指标？", competency="项目深度"
        ),
    )

    # 暂停是业务状态；图本身仍停在 interrupt，恢复后按原逻辑继续
    session.status = "ongoing"
    db_session.commit()
    graph.invoke(Command(resume={"answer": "P95。"}), config)

    turns = interview_graph.engine.turns_of(db_session, session.id)
    assert len(turns) == 2
    assert turns[1].action == "followup"
    assert turns[1].depth == 1


def test_graph_emits_node_stage_events(monkeypatch, db_session):
    session = _seed(db_session)
    graph = interview_graph.build_graph(InMemorySaver())
    config = _config(db_session, session)
    graph.invoke({"session_id": session.id}, config)

    monkeypatch.setattr(interview_graph, "judge_answer", lambda **kwargs: _judge())
    monkeypatch.setattr(
        interview_graph,
        "decide",
        lambda **kwargs: DirectorDecision(
            action="ask", question="你负责哪一块？", competency="项目深度"
        ),
    )

    events = []
    for mode, chunk in graph.stream(
        Command(resume={"answer": "回答"}), config, stream_mode=["updates", "custom"]
    ):
        if mode == "custom":
            events.append(chunk)

    starts = [event["node"] for event in events if event["status"] == "start"]
    assert starts[:2] == ["judge", "director"]
    assert "persist" in starts
    judge_done = next(
        event for event in events if event["node"] == "judge" and event["status"] == "done"
    )
    assert judge_done["detail"]["verdict"] == "good"


def test_director_failure_after_judge_keeps_answer(monkeypatch, db_session):
    """面试官出题失败时，判卷结果不应被一起丢弃。

    历史现象：提交回答后判卷成功、出题失败，前端提示失败；用户重试时
    又回到同一道题——因为整轮事务被回滚，answer 一起没了。
    """
    session = _seed(db_session)
    graph = interview_graph.build_graph(InMemorySaver())
    config = _config(db_session, session)
    graph.invoke({"session_id": session.id}, config)

    monkeypatch.setattr(interview_graph, "judge_answer", lambda **kwargs: _judge())

    def boom(**kwargs):
        raise RuntimeError("director down")

    monkeypatch.setattr(interview_graph, "decide", boom)

    with pytest.raises(RuntimeError):
        graph.invoke(Command(resume={"answer": "我负责订单模块。"}), config)

    turns = interview_graph.engine.turns_of(db_session, session.id)
    assert turns[0].answer == "我负责订单模块。"
    assert turns[0].verdict == "good"
    # 判卷已完成，checkpoint 应停在出题阶段而不是退回等待回答
    # 判卷已完成，checkpoint 停在出题阶段（director），因此可以只重试出题
    assert graph.get_state(config).next == ("director",)


def test_next_question_continues_after_director_failure(monkeypatch, db_session):
    """出题失败后，可以从 checkpoint 只补出题，不重复判卷。"""
    session = _seed(db_session)
    graph = interview_graph.build_graph(InMemorySaver())
    monkeypatch.setattr(interview_graph, "get_graph", lambda: graph)
    config = _config(db_session, session)
    graph.invoke({"session_id": session.id}, config)

    monkeypatch.setattr(interview_graph, "judge_answer", lambda **kwargs: _judge())

    def boom(**kwargs):
        raise RuntimeError("director down")

    monkeypatch.setattr(interview_graph, "decide", boom)
    with pytest.raises(RuntimeError):
        graph.invoke(Command(resume={"answer": "我负责订单模块。"}), config)

    monkeypatch.setattr(
        interview_graph,
        "decide",
        lambda **kwargs: DirectorDecision(
            action="ask",
            question="那这个模块的峰值 QPS 是多少？",
            competency="项目深度",
        ),
    )
    list(interview_graph.stream_next_question_events(db_session, session.id))

    turns = interview_graph.engine.turns_of(db_session, session.id)
    assert len(turns) == 2
    assert turns[0].verdict == "good"  # 判卷没被丢
    assert turns[1].question == "那这个模块的峰值 QPS 是多少？"
