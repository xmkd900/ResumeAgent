"""面试官决策与总分聚合的回归测试。

锁住两条产品底线：
1. "先说对个大概、被追问就露馅"不能被平均分稀释；
2. 岗位核心能力不达标，总分不能靠其他题刷上去。
"""

from app.models import InterviewTurn
from app.services import interview_engine as engine
from app.services.interview_director import DirectorDecision, decide


def _turn(
    *,
    index: int,
    competency: str,
    score: int | None,
    answer: str | None = "答了",
    depth: int = 0,
    judgement: dict | None = None,
) -> InterviewTurn:
    return InterviewTurn(
        session_id=1,
        turn_index=index,
        action="ask" if depth == 0 else "followup",
        source="resume",
        depth=depth,
        competency=competency,
        question=f"第 {index} 题",
        answer=answer,
        verdict="good" if (score or 0) >= 80 else "partial",
        score=score,
        judgement=judgement or {},
    )


def test_followup_failure_drags_competency_down():
    turns = [
        _turn(index=1, competency="消息队列", score=90),
        _turn(index=2, competency="消息队列", score=50, depth=2),
    ]

    per = engine.competency_scores(turns)

    # 追问权重更高：(90*1 + 50*1.5) / 2.5 = 66
    assert per["消息队列"] == 66


def test_must_competency_gate_caps_total():
    briefing = {
        "jd_requirements": [
            {"text": "熟悉 MySQL", "kind": "must", "competency": "MySQL"},
            {"text": "了解 Redis", "kind": "nice", "competency": "Redis"},
        ]
    }
    turns = [
        _turn(index=1, competency="项目深度", score=100),
        _turn(index=2, competency="Redis", score=90),
        _turn(index=3, competency="MySQL", score=54),
    ]

    score, decision, notes, _ = engine.aggregate_score(turns=turns, briefing=briefing)

    assert score == 64
    assert decision == "fail"
    assert any("核心能力未达标" in note for note in notes)


def test_unanswered_questions_cap_total():
    briefing: dict = {}
    turns = [
        _turn(index=1, competency="项目深度", score=90),
        _turn(index=2, competency="MySQL", score=90),
        _turn(index=3, competency="Redis", score=None, answer=None),
        _turn(index=4, competency="消息队列", score=None, answer=None),
        _turn(index=5, competency="并发", score=None, answer=None),
    ]

    score, decision, notes, _ = engine.aggregate_score(turns=turns, briefing=briefing)

    assert score == 60
    assert decision == "fail"
    assert any("未作答" in note for note in notes)


def test_same_topic_rephrase_is_treated_as_duplicate():
    turns = [
        _turn(index=1, competency="MySQL", score=70),
    ]
    turns[0].question = (
        "你简历里提到对 MySQL 的 B+ 树索引原理比较了解，"
        "能解释一下为什么它比二叉查找树更适合作为数据库索引结构吗？"
    )

    rephrased = (
        "既然你提到对 B+ 树索引原理有深入了解，能结合结构特性解释一下"
        "为什么它相比二叉查找树，在处理大规模磁盘数据时性能更好吗？"
    )

    assert engine.too_similar(rephrased, turns, "MySQL索引")
    assert not engine.too_similar(rephrased, turns, "Redis")


def test_director_must_probe_before_changing_topic(monkeypatch):
    """上一轮判卷标了待验真，面试官想换话题时必须被打回一次，改成追问。"""
    turns = [
        _turn(
            index=1,
            competency="消息队列",
            score=70,
            judgement={
                "probe_needed": True,
                "probe_target": "QPS 从 800 提到 3000 的压测条件",
            },
        )
    ]

    prompts: list[str] = []

    def fake_call_json(**kwargs):
        prompts.append(kwargs["user"])
        if len(prompts) == 1:
            return DirectorDecision(
                action="ask", question="我们聊聊 Redis 缓存吧？", competency="Redis"
            )
        return DirectorDecision(
            action="followup",
            followup_kind="verify",
            probe_quote="QPS 从 800 提到 3000",
            question="QPS 从 800 到 3000，这个数字是在什么场景下压出来的？",
            competency="消息队列",
        )

    monkeypatch.setattr("app.services.interview_director._call_json", fake_call_json)

    decision = decide(
        briefing={"position": "后端开发", "jd_requirements": [], "claims": [], "catalog": []},
        turns=turns,
        asked_count=1,
        min_questions=4,
        max_questions=8,
    )

    assert len(prompts) == 2
    assert "未经证实的表述" in prompts[1]
    assert decision.action == "followup"
    assert decision.followup_kind == "verify"


def test_compound_marker_does_not_flag_normal_conjunction():
    """「以及」是正常连词，不能因为出现它就判成复合问句。"""
    assert not engine.is_compound("Redis 和 MySQL 以及 MQ 的区别是什么？")
    assert engine.is_compound("你项目里为什么选它？另外一致性怎么保证？")
    assert engine.is_compound("另外想确认一下，你项目里的缓存是怎么做的？")


def test_must_gate_tolerates_competency_naming_variants():
    """岗位要求写 MySQL、轮次写 MySQL索引，应视为同一能力项。"""
    briefing = {
        "jd_requirements": [
            {"text": "熟悉 MySQL", "kind": "must", "competency": "MySQL"},
        ]
    }
    turns = [
        _turn(index=1, competency="项目深度", score=100),
        _turn(index=2, competency="MySQL索引", score=54),
    ]

    score, decision, notes, _ = engine.aggregate_score(turns=turns, briefing=briefing)

    assert score == 64
    assert decision == "fail"
    assert any("核心能力未达标" in note for note in notes)
