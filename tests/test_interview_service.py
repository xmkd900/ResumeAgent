import json

import pytest
from sqlalchemy import select

from app.models import (
    InterviewQuestion,
    InterviewSession,
    InterviewTurn,
    Resume,
    ResumeClaim,
    User,
)
from app.schemas.interview import ClaimDraft, JudgementOut
from app.services.claim_extraction import ClaimExtractionError
from app.services.interview import (
    InvalidSessionState,
    SessionNotFound,
    create_interview,
    finish_interview,
    get_interview_detail,
    pause_interview,
    resume_interview,
    submit_answer,
)
from app.services.interview_director import (
    BankChoice,
    DirectorDecision,
    EvaluationNarrative,
    OpeningQuestion,
)
from app.services.interview_judge import JudgeError

BRIEFING = {
    "version": 1,
    "domain": "backend",
    "position": "后端开发",
    "jd_requirements": [{"text": "熟悉 MySQL 索引", "kind": "must", "competency": "MySQL"}],
    "catalog": [{"competency": "MySQL", "count": 3, "types": ["concept"]}],
    "claims": [],
    "resume_excerpt": "",
}


def _question(competency: str = "MySQL", content: str = "联合索引的最左前缀原则是什么？"):
    return InterviewQuestion(
        domain="backend",
        position="后端开发",
        topic=competency,
        competency=competency,
        question_type="concept",
        difficulty="mid",
        content=content,
        expected_points=["最左前缀", "范围查询后失效"],
        rubric={"must": ["最左前缀"]},
        followup_chain=["跳过最左列会怎样？"],
        probe_dimensions=["原理"],
        max_depth=2,
        source="manual",
        status="published",
        version=1,
        tags=[competency],
    )


def _user(db) -> User:
    user = User(username="interview_user", password_hash="x")
    db.add(user)
    db.commit()
    return user


def _session(db, user: User, *, max_questions: int = 12, questions: list[str] | None = None):
    """直接构造一个已提问的会话，跳过建会话阶段的模型调用。"""
    session = InterviewSession(
        user_id=user.id,
        position="后端开发",
        status="ongoing",
        max_questions=max_questions,
        min_questions=1,
        asked_count=0,
        briefing=dict(BRIEFING),
        coverage={"competencies": [], "claim_ids": []},
    )
    db.add(session)
    db.flush()

    for index, text in enumerate(questions or ["先讲讲你最近做的项目。"], start=1):
        db.add(
            InterviewTurn(
                session_id=session.id,
                turn_index=index,
                action="open" if index == 1 else "ask",
                source="generated",
                depth=0,
                competency="项目深度" if index == 1 else "MySQL",
                question=text,
                expected_points=["背景", "职责"],
                rubric={},
            )
        )
        session.asked_count = index
    db.commit()
    db.refresh(session)
    return session


def _judge(verdict: str = "good", score: int = 90) -> JudgementOut:
    return JudgementOut(
        verdict=verdict,
        score=score,
        hit_points=["背景"],
        missing_points=["职责"],
        followup_hint="个人职责边界",
        feedback="讲清了背景。",
    )


def test_create_interview_writes_only_opening(monkeypatch, db_session):
    user = _user(db_session)
    db_session.add(_question())
    db_session.commit()

    monkeypatch.setattr(
        "app.services.interview.build_briefing",
        lambda **kwargs: (
            dict(BRIEFING),
            OpeningQuestion(
                question="先介绍一下你自己，重点讲讲和这个岗位最相关的项目。",
                competency="自我介绍",
                expected_points=["定位", "相关经历"],
            ),
        ),
    )

    detail = create_interview(
        db_session,
        user_id=user.id,
        position="后端开发",
        resume_id=None,
        jd_text="熟悉 MySQL 索引",
    )

    assert detail.status == "ongoing"
    assert detail.asked_count == 1
    assert detail.max_questions == 12
    assert len(detail.turns) == 1
    assert detail.turns[0].action == "open"
    assert "介绍" in detail.turns[0].question
    assert detail.current_question is not None
    assert detail.current_question.turn_index == 1
    # 不预生成：只有开场这一题
    assert detail.remaining_questions == 11


def test_answer_followup_keeps_topic_and_depth(monkeypatch, db_session):
    user = _user(db_session)
    session = _session(db_session, user)

    monkeypatch.setattr("app.services.interview_graph.judge_answer", lambda **kwargs: _judge())
    monkeypatch.setattr(
        "app.services.interview_graph.decide",
        lambda **kwargs: DirectorDecision(
            action="followup",
            reason="回答停在结论，需要追一层",
            competency="项目深度",
            question="你刚才说负责订单模块，具体是你独立做的还是和别人一起？",
            expected_points=["职责边界", "协作方式"],
        ),
    )

    result = submit_answer(
        db_session, user_id=user.id, session_id=session.id, answer="我负责订单模块。"
    )

    assert result.finished is False
    assert result.next_question is not None
    assert result.next_question.depth == 1
    assert result.next_question.competency == "项目深度"
    assert result.asked_count == 2
    db_session.refresh(session)
    assert session.asked_followups == 1
    # 追问不算新能力覆盖
    assert session.coverage["competencies"] == []


def test_director_finish_closes_session(monkeypatch, db_session):
    user = _user(db_session)
    session = _session(db_session, user, questions=["讲讲你的项目。"])

    monkeypatch.setattr("app.services.interview_graph.judge_answer", lambda **kwargs: _judge())
    monkeypatch.setattr(
        "app.services.interview_graph.decide",
        lambda **kwargs: DirectorDecision(action="finish", reason="简历已问透"),
    )
    monkeypatch.setattr(
        "app.services.interview_engine.write_evaluation",
        lambda **kwargs: EvaluationNarrative(
            headline="基础扎实",
            description="能讲清项目背景。",
            strengths=["项目背景清楚"],
            improvements=["补上验证方式"],
        ),
    )

    result = submit_answer(
        db_session, user_id=user.id, session_id=session.id, answer="我做了订单系统。"
    )

    assert result.finished is True
    assert result.next_question is None
    db_session.refresh(session)
    assert session.status == "finished"
    assert session.overall_score == 90
    assert session.evaluation["headline"] == "基础扎实"
    assert session.evaluation["stats"][0]["label"] == "回答轮次"


def test_budget_cap_ends_without_asking_director(monkeypatch, db_session):
    user = _user(db_session)
    session = _session(db_session, user, max_questions=1)

    monkeypatch.setattr("app.services.interview_graph.judge_answer", lambda **kwargs: _judge())
    called: list[str] = []
    monkeypatch.setattr(
        "app.services.interview_graph.decide",
        lambda **kwargs: called.append("decide")
        or DirectorDecision(action="ask", question="下一题"),
    )
    monkeypatch.setattr(
        "app.services.interview_engine.write_evaluation",
        lambda **kwargs: EvaluationNarrative(headline="结束", description="到预算上限"),
    )

    result = submit_answer(db_session, user_id=user.id, session_id=session.id, answer="回答")

    assert result.finished is True
    assert called == []  # 预算用尽时不再调用模型


def test_duplicate_question_triggers_redirection(monkeypatch, db_session):
    user = _user(db_session)
    session = _session(db_session, user, questions=["请讲讲你的项目。"])

    decisions = [
        DirectorDecision(action="ask", question="请讲讲你的项目。", competency="项目深度"),
        DirectorDecision(action="ask", question="这个项目里你负责哪一部分？", competency="项目"),
    ]

    def fake_decide(**kwargs):
        return decisions.pop(0)

    monkeypatch.setattr("app.services.interview_graph.judge_answer", lambda **kwargs: _judge())
    monkeypatch.setattr("app.services.interview_graph.decide", fake_decide)

    result = submit_answer(
        db_session, user_id=user.id, session_id=session.id, answer="做了订单系统。"
    )

    assert result.next_question is not None
    assert "负责哪一部分" in result.next_question.content
    assert decisions == []


def test_judge_failure_leaves_turn_unanswered(monkeypatch, db_session):
    user = _user(db_session)
    session = _session(db_session, user)

    def fail(**kwargs):
        raise JudgeError("模型超时", 502)

    monkeypatch.setattr("app.services.interview_graph.judge_answer", fail)

    with pytest.raises(JudgeError):
        submit_answer(db_session, user_id=user.id, session_id=session.id, answer="回答")

    db_session.refresh(session)
    assert session.asked_count == 1
    detail = get_interview_detail(db_session, user_id=user.id, session_id=session.id)
    assert detail.current_question is not None
    assert detail.turns[0].answer is None


def test_pause_blocks_answer_and_resume_restores(monkeypatch, db_session):
    user = _user(db_session)
    session = _session(db_session, user)

    paused = pause_interview(db_session, user_id=user.id, session_id=session.id)
    assert paused.status == "paused"
    assert paused.current_question is None

    with pytest.raises(InvalidSessionState):
        submit_answer(db_session, user_id=user.id, session_id=session.id, answer="回答")

    resumed = resume_interview(db_session, user_id=user.id, session_id=session.id)
    assert resumed.status == "ongoing"
    assert resumed.current_question is not None


def test_bank_search_uses_rubric_from_database(monkeypatch, db_session):
    user = _user(db_session)
    question = _question()
    db_session.add(question)
    db_session.commit()
    session = _session(db_session, user)

    monkeypatch.setattr("app.services.interview_graph.judge_answer", lambda **kwargs: _judge())
    monkeypatch.setattr(
        "app.services.interview_graph.decide",
        lambda **kwargs: DirectorDecision(
            action="search_bank",
            reason="需要一道索引基础题",
            competency="MySQL",
            search_query="联合索引 最左前缀",
            search_competency="MySQL",
        ),
    )
    monkeypatch.setattr(
        "app.services.interview_graph.choose_from_bank",
        lambda **kwargs: BankChoice(
            question_id=question.id,
            question="你项目里的慢查询，怎么用联合索引解决？",
            competency="MySQL",
            expected_points=["最左前缀"],
        ),
    )

    result = submit_answer(
        db_session, user_id=user.id, session_id=session.id, answer="用 explain 看过。"
    )

    assert result.next_question is not None
    turn = db_session.scalar(select(InterviewTurn).where(InterviewTurn.turn_index == 2))
    assert turn is not None
    assert turn.question_id == question.id
    assert turn.rubric == question.rubric
    assert turn.source == "bank"


def test_finish_is_idempotent(monkeypatch, db_session):
    user = _user(db_session)
    session = _session(db_session, user)
    monkeypatch.setattr(
        "app.services.interview_engine.write_evaluation",
        lambda **kwargs: EvaluationNarrative(headline="完成", description="总结"),
    )

    first = finish_interview(db_session, user_id=user.id, session_id=session.id)
    second = finish_interview(db_session, user_id=user.id, session_id=session.id)

    assert first.evaluation is not None
    assert second.evaluation.score == first.evaluation.score
    assert second.status == "finished"


def test_ownership_is_checked(db_session):
    user = _user(db_session)
    other = User(username="other_user", password_hash="x")
    db_session.add(other)
    db_session.commit()
    session = _session(db_session, user)

    with pytest.raises(SessionNotFound):
        get_interview_detail(db_session, user_id=other.id, session_id=session.id)


# --------------------------------------------------------------------------- #
# API
# --------------------------------------------------------------------------- #
def _auth(client) -> dict:
    username = "interview_api_user"
    password = "pass12345"
    client.post("/api/v1/auth/register", json={"username": username, "password": password})
    token = client.post(
        "/api/v1/auth/login", json={"username": username, "password": password}
    ).json()["access_token"]
    return {"Authorization": f"Bearer {token}"}


def test_api_create_answer_pause_finish(monkeypatch, client, db_session):
    db_session.add(_question())
    db_session.commit()
    headers = _auth(client)

    monkeypatch.setattr(
        "app.services.interview.build_briefing",
        lambda **kwargs: (
            dict(BRIEFING),
            OpeningQuestion(question="先做个自我介绍吧。", competency="自我介绍"),
        ),
    )
    monkeypatch.setattr("app.services.interview_graph.judge_answer", lambda **kwargs: _judge())
    monkeypatch.setattr(
        "app.services.interview_graph.decide",
        lambda **kwargs: DirectorDecision(
            action="ask", question="你项目里最难的技术点是什么？", competency="项目深度"
        ),
    )
    monkeypatch.setattr(
        "app.services.interview_engine.write_evaluation",
        lambda **kwargs: EvaluationNarrative(headline="完成", description="总结"),
    )

    created = client.post("/api/v1/interviews", headers=headers, json={"position": "后端开发"})
    assert created.status_code == 201, created.text
    payload = created.json()
    assert payload["asked_count"] == 1
    assert payload["current_question"]["turn_index"] == 1
    session_id = payload["id"]

    answered = client.post(
        f"/api/v1/interviews/{session_id}/answer",
        headers=headers,
        json={"answer": "我做过订单系统。"},
    )
    assert answered.status_code == 200, answered.text
    assert answered.json()["next_question"]["turn_index"] == 2
    assert answered.json()["judgement"]["score"] == 90

    paused = client.post(f"/api/v1/interviews/{session_id}/pause", headers=headers)
    assert paused.status_code == 200
    assert paused.json()["status"] == "paused"

    blocked = client.post(
        f"/api/v1/interviews/{session_id}/answer",
        headers=headers,
        json={"answer": "暂停期间提交"},
    )
    assert blocked.status_code == 409

    resumed = client.post(f"/api/v1/interviews/{session_id}/resume", headers=headers)
    assert resumed.status_code == 200
    assert resumed.json()["status"] == "ongoing"

    finished = client.post(f"/api/v1/interviews/{session_id}/finish", headers=headers)
    assert finished.status_code == 200
    assert finished.json()["status"] == "finished"


def test_api_requires_auth(client):
    assert client.post("/api/v1/interviews", json={"position": "后端开发"}).status_code == 401


def test_compound_question_is_sent_back_once(monkeypatch, db_session):
    user = _user(db_session)
    session = _session(db_session, user, questions=["讲讲你的项目。"])

    decisions = [
        DirectorDecision(
            action="ask",
            question="你用了 Redis，为什么选它？另外一致性怎么保证？",
            competency="Redis",
        ),
        DirectorDecision(
            action="ask",
            question="你项目里为什么选 Redis，而不是本地缓存？",
            competency="Redis",
        ),
    ]
    monkeypatch.setattr("app.services.interview_graph.judge_answer", lambda **kwargs: _judge())
    monkeypatch.setattr(
        "app.services.interview_graph.decide", lambda **kwargs: decisions.pop(0)
    )

    result = submit_answer(
        db_session, user_id=user.id, session_id=session.id, answer="用了 Redis 做缓存。"
    )

    assert result.next_question is not None
    assert result.next_question.content.count("？") == 1
    assert "本地缓存" in result.next_question.content


# --------------------------------------------------------------------------- #
# 简历要点：建会话时兜底抽取
# --------------------------------------------------------------------------- #
def _resume(db, user: User, raw_text: str = "负责订单系统开发，使用 MySQL 与 Redis。") -> Resume:
    resume = Resume(
        user_id=user.id,
        filename="resume.pdf",
        file_path="unused.pdf",
        file_size=10,
        parse_status="done",
        raw_text=raw_text,
    )
    db.add(resume)
    db.commit()
    return resume


def _draft() -> ClaimDraft:
    return ClaimDraft(
        claim_type="project",
        title="订单系统",
        evidence_quote="负责订单系统开发，使用 MySQL 与 Redis。",
        tech_tags=["MySQL", "Redis"],
        confidence=0.9,
    )


def _fake_briefing(captured: dict):
    def build(**kwargs):
        captured.update(kwargs)
        return (
            dict(BRIEFING),
            OpeningQuestion(question="先介绍一下你自己。", competency="自我介绍"),
        )

    return build


def test_create_interview_extracts_claims_when_missing(monkeypatch, db_session):
    user = _user(db_session)
    db_session.add(_question())
    db_session.commit()
    resume = _resume(db_session, user)

    captured: dict = {}
    monkeypatch.setattr("app.services.interview.extract_claims", lambda text: [_draft()])
    monkeypatch.setattr(
        "app.services.interview.build_briefing", _fake_briefing(captured)
    )

    detail = create_interview(
        db_session,
        user_id=user.id,
        position="后端开发",
        resume_id=resume.id,
        jd_text=None,
    )

    assert detail.status == "ongoing"
    # 抽出来的要点必须进入 briefing，否则面试官仍然问不到项目
    assert len(captured["claims"]) == 1
    assert captured["claims"][0].title == "订单系统"
    assert len(db_session.scalars(select(ResumeClaim)).all()) == 1

    session = db_session.get(InterviewSession, detail.id)
    assert session is not None
    assert session.briefing["claims_source"] == "extracted"


def test_create_interview_degrades_when_claim_extraction_fails(monkeypatch, db_session):
    user = _user(db_session)
    db_session.add(_question())
    db_session.commit()
    resume = _resume(db_session, user)

    captured: dict = {}

    def boom(text):
        raise ClaimExtractionError("模型超时", 502)

    monkeypatch.setattr("app.services.interview.extract_claims", boom)
    monkeypatch.setattr(
        "app.services.interview.build_briefing", _fake_briefing(captured)
    )

    detail = create_interview(
        db_session,
        user_id=user.id,
        position="后端开发",
        resume_id=resume.id,
        jd_text=None,
    )

    # 抽取失败只降级，不能让面试建不起来
    assert detail.status == "ongoing"
    assert captured["claims"] == []
    assert db_session.scalars(select(ResumeClaim)).all() == []
    session = db_session.get(InterviewSession, detail.id)
    assert session.briefing["claims_source"] == "failed"


def test_create_interview_skips_extraction_when_claims_exist(monkeypatch, db_session):
    user = _user(db_session)
    db_session.add(_question())
    db_session.commit()
    resume = _resume(db_session, user)
    db_session.add(
        ResumeClaim(
            resume_id=resume.id,
            claim_type="project",
            title="订单系统",
            evidence_quote="负责订单系统开发，使用 MySQL 与 Redis。",
            tech_tags=["MySQL"],
            confidence=0.9,
        )
    )
    db_session.commit()

    calls: list[str] = []
    monkeypatch.setattr(
        "app.services.interview.extract_claims",
        lambda text: calls.append(text) or [],
    )
    monkeypatch.setattr(
        "app.services.interview.build_briefing", _fake_briefing({})
    )

    create_interview(
        db_session,
        user_id=user.id,
        position="后端开发",
        resume_id=resume.id,
        jd_text=None,
    )

    assert calls == []  # 已有要点时不重复烧 token


def test_sse_stream_reports_stage_then_result(monkeypatch, client, db_session):
    db_session.add(_question())
    db_session.commit()
    headers = _auth(client)

    monkeypatch.setattr(
        "app.services.interview.build_briefing",
        lambda **kwargs: (
            dict(BRIEFING),
            OpeningQuestion(question="先做个自我介绍吧。", competency="自我介绍"),
        ),
    )
    monkeypatch.setattr("app.services.interview_graph.judge_answer", lambda **kwargs: _judge())
    monkeypatch.setattr(
        "app.services.interview_graph.decide",
        lambda **kwargs: DirectorDecision(
            action="ask", question="你项目里最难的技术点是什么？", competency="项目深度"
        ),
    )

    created = client.post("/api/v1/interviews", headers=headers, json={"position": "后端开发"})
    assert created.status_code == 201, created.text
    session_id = created.json()["id"]

    with client.stream(
        "POST",
        f"/api/v1/interviews/{session_id}/answer/stream",
        headers=headers,
        json={"answer": "我做过订单系统。"},
    ) as response:
        assert response.status_code == 200, response.read()
        assert response.headers["content-type"].startswith("text/event-stream")
        body = "".join(response.iter_text())

    # 节点级进度：至少能看到判卷与出题两个阶段
    assert "event: stage" in body
    assert '"node": "judge"' in body
    assert '"node": "persist"' in body
    assert "event: result" in body

    frames = [frame for frame in body.split("\n\n") if frame.strip()]
    result_frame = next(frame for frame in frames if frame.startswith("event: result"))
    data = json.loads(result_frame.split("data:", 1)[1].strip())
    assert data["judgement"]["score"] == 90
    assert data["next_question"]["content"] == "你项目里最难的技术点是什么？"


def test_sse_stream_rejects_paused_session(monkeypatch, client, db_session):
    db_session.add(_question())
    db_session.commit()
    headers = _auth(client)
    monkeypatch.setattr(
        "app.services.interview.build_briefing",
        lambda **kwargs: (
            dict(BRIEFING),
            OpeningQuestion(question="先做个自我介绍吧。", competency="自我介绍"),
        ),
    )

    created = client.post("/api/v1/interviews", headers=headers, json={"position": "后端开发"})
    session_id = created.json()["id"]
    client.post(f"/api/v1/interviews/{session_id}/pause", headers=headers)

    response = client.post(
        f"/api/v1/interviews/{session_id}/answer/stream",
        headers=headers,
        json={"answer": "暂停期间提交"},
    )
    assert response.status_code == 409
