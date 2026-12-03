"""面试官追问护栏的行为契约。

背景（2026-11-26 实测）：对同一个点（"延迟双删的延迟时间"）连续追问 3 轮，
分数 0 → 22 → 更低，每轮换措辞但毫无进展。验真的目的是区分"真做过"和"背过"，
不是把人问倒。
"""

from app.models import InterviewTurn
from app.services.interview_director import (
    _followup_hint,
    _followup_streak,
    _pending_probe,
    _probe_stalled,
)


def _turn(
    index: int,
    *,
    action: str = "followup",
    depth: int = 1,
    score: int | None = 50,
    verdict: str = "partial",
    probe_needed: bool = True,
    probe_target: str = "延迟双删的延迟时间怎么定",
    declared_unknown: bool = False,
) -> InterviewTurn:
    return InterviewTurn(
        session_id=1,
        turn_index=index,
        action=action,
        source="generated",
        depth=depth,
        competency="缓存一致性",
        question=f"第 {index} 题",
        answer="答了",
        verdict=verdict,
        score=score,
        judgement={
            "probe_needed": probe_needed,
            "probe_target": probe_target,
            "declared_unknown": declared_unknown,
        },
    )


def test_pending_probe_allows_one_retry_after_single_bad():
    """第一次被追问判 bad：还要给一次机会，不能立刻放弃验真。"""
    turns = [
        _turn(1, action="ask", depth=0, score=0, verdict="bad"),
        _turn(2, depth=1, score=0, verdict="bad"),
    ]

    assert _probe_stalled(turns) is False
    assert _pending_probe(turns) == "延迟双删的延迟时间怎么定"


def test_pending_probe_stops_after_two_bad_followups():
    """连续两次追问都判 bad：这块确实空白，停止追问。"""
    turns = [
        _turn(1, action="ask", depth=0, score=0, verdict="bad"),
        _turn(2, depth=1, score=0, verdict="bad"),
        _turn(3, depth=2, score=22, verdict="bad"),
    ]

    assert _probe_stalled(turns) is True
    assert _pending_probe(turns) == ""


def test_pending_probe_continues_when_one_round_makes_progress():
    """其中一轮不是 bad：说明还有信息增量，继续验真。"""
    turns = [
        _turn(1, action="ask", depth=0, score=40, verdict="bad"),
        _turn(2, depth=1, score=70, verdict="partial"),
    ]

    assert _probe_stalled(turns) is False
    assert _pending_probe(turns)


def test_pending_probe_resets_after_topic_change():
    """中间换过题，就不是"同一个点纠缠"，应重新允许追问。"""
    turns = [
        _turn(1, action="ask", depth=0, score=20, verdict="bad"),
        _turn(2, depth=1, score=20, verdict="bad"),
        _turn(3, action="ask", depth=0, score=20, verdict="bad"),
        _turn(4, depth=1, score=20, verdict="bad"),
    ]

    assert _probe_stalled(turns) is False
    assert _pending_probe(turns)


def test_pending_probe_stops_when_candidate_admits_unknown():
    """候选人明确说不会，再追问只是换个说法重复羞辱。"""
    turns = [_turn(1, action="ask", depth=0, verdict="bad", declared_unknown=True)]

    assert _pending_probe(turns) == ""


def test_pending_probe_respects_depth_limit():
    """深度到 3 层一律停止，即使判卷仍有验真建议。"""
    turns = [
        _turn(1, action="ask", depth=0),
        _turn(2, depth=1),
        _turn(3, depth=2),
        _turn(4, depth=3),
    ]

    assert _pending_probe(turns) == ""


def test_followup_streak_counts_only_contiguous():
    """连续追问计数遇到换题就断。"""
    turns = [
        _turn(1, action="ask", depth=0),
        _turn(2, depth=1),
        _turn(3, depth=2),
        _turn(4, action="ask", depth=0),
    ]

    assert _followup_streak(turns) == 0

    turns.append(_turn(5, depth=1))
    assert _followup_streak(turns) == 1


def test_followup_hint_warns_after_two_rounds():
    """连续两次之后给模型一句明确的换方向提示。"""
    one = [_turn(1, action="ask", depth=0), _turn(2, depth=1)]
    assert _followup_hint(one) == "无"

    two = one + [_turn(3, depth=2)]
    hint = _followup_hint(two)
    assert "已连续追问 2 次" in hint
    assert "换考点" in hint


def test_question_problem_blocks_repeat_and_compound_before_persist():
    """重复题/复合问句在决策阶段就拦下，省掉 persist 里的第二次出题。"""
    from app.models import InterviewTurn
    from app.services.interview_director import DirectorDecision, _question_problem

    asked = InterviewTurn(
        session_id=1,
        turn_index=1,
        action="ask",
        source="generated",
        depth=0,
        competency="锁",
        question="synchronized 和 ReentrantLock 有什么区别？",
    )

    repeated = DirectorDecision(
        action="ask",
        question="synchronized 和 ReentrantLock 有什么区别？",
        competency="锁",
    )
    assert "重复" in _question_problem(repeated, [asked])

    compound = DirectorDecision(
        action="ask",
        question="synchronized 有什么缺点？它的锁升级过程是怎样的？",
        competency="锁",
    )
    assert "一次只能问一个" in _question_problem(compound, [asked])

    fresh = DirectorDecision(
        action="ask",
        question="你在项目里怎么决定用哪种锁？",
        competency="锁",
    )
    assert _question_problem(fresh, [asked]) is None
