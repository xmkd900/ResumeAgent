"""档位规则：要点覆盖作为档位下限。

背景（EVAL.md 2.6）：档位原先只由五维总分切（覆盖仅占 25/100），
于是"要点全中但讲得平淡"会掉到 partial，"要点中一半但讲得花哨"反而能到 good，
与人工"看答到没有"的判断不一致。改为覆盖下限后，三批评估数据同时提升。

本文件锁住规则本身，防止后续调整打分逻辑时被无意改回去。
"""

import pytest

from app.services.interview_judge import (
    COVERAGE_GOOD,
    COVERAGE_PARTIAL,
    JudgeOutput,
    PointVerdict,
    score_judgement,
)

# 足够长的引用，保证 locate_quote 能定位（否则 covered 会被降级为 partial）
ANCHOR = "这是一段用于验证引用定位的回答正文，长度足够。"


def _build(
    statuses: list[str],
    *,
    specificity: int = 20,
    reasoning: int = 20,
    authenticity: int = 12,
    clarity: int = 8,
) -> JudgeOutput:
    points = [
        PointVerdict(id=index + 1, status=status, quote=ANCHOR)
        for index, status in enumerate(statuses)
    ]
    return JudgeOutput(
        points=points,
        specificity=specificity,
        reasoning=reasoning,
        authenticity=authenticity,
        clarity=clarity,
    )


def _score(output: JudgeOutput, expected: list[str]):
    return score_judgement(output=output, expected_points=expected, answer=ANCHOR)


def test_thresholds_are_documented_values():
    """阈值变化必须有意识地改，不能顺手调。"""
    assert COVERAGE_GOOD == 0.80
    assert COVERAGE_PARTIAL == 0.20


def test_full_coverage_lifts_to_good_even_when_score_is_low():
    """要点全中但表述平淡（分数不高）→ 仍应是 good。"""
    output = _build(
        ["covered", "covered", "covered", "covered"],
        specificity=8,
        reasoning=8,
        authenticity=6,
        clarity=5,
    )
    judgement = _score(output, ["a", "b", "c", "d"])
    assert judgement.score < 80, "本用例的前提是总分低于 good 阈值"
    assert judgement.verdict == "good", "覆盖 1.00 应把档位抬到 good"


def test_partial_coverage_lifts_bad_to_partial():
    """覆盖 1/4（>=0.20）时不应被判 bad。"""
    output = _build(
        ["covered", "missing", "missing", "missing"],
        specificity=5,
        reasoning=5,
        authenticity=4,
        clarity=4,
    )
    judgement = _score(output, ["a", "b", "c", "d"])
    assert judgement.score < 60, "本用例的前提是总分低于 partial 阈值"
    assert judgement.verdict == "partial"


def test_no_coverage_stays_bad():
    output = _build(["missing", "missing", "missing"], specificity=3, reasoning=3)
    judgement = _score(output, ["a", "b", "c"])
    assert judgement.verdict == "bad"


def test_coverage_rule_never_lowers_verdict():
    """覆盖低但总分高（靠具体性/推理拿分）时，不能被规则降档。"""
    output = _build(
        ["missing", "missing", "missing", "missing"],
        specificity=25,
        reasoning=25,
        authenticity=15,
        clarity=10,
    )
    judgement = _score(output, ["a", "b", "c", "d"])
    # 全缺失会触发 35 分封顶，这里只验证"没有被覆盖规则额外往下压"
    assert judgement.verdict in {"bad", "partial"}
    assert judgement.capped_by, "全缺失应记录封顶原因"


@pytest.mark.parametrize(
    ("covered", "partial", "expected_min"),
    [
        (4, 0, "good"),   # 1.000
        (3, 1, "good"),   # 0.875
        (3, 0, "partial"),  # 0.750
        (1, 1, "partial"),  # 0.375
    ],
)
def test_coverage_floor_matrix(covered, partial, expected_min):
    statuses = (
        ["covered"] * covered
        + ["partial"] * partial
        + ["missing"] * (4 - covered - partial)
    )
    output = _build(statuses, specificity=6, reasoning=6, authenticity=5, clarity=4)
    judgement = _score(output, ["a", "b", "c", "d"])
    order = {"bad": 0, "partial": 1, "good": 2}
    if expected_min == "good":
        assert judgement.verdict == "good"
    else:
        assert order[judgement.verdict] >= order[expected_min]


def test_coverage_below_partial_floor_does_not_lift():
    """覆盖 0.125（仅 1 条 partial）低于下限，不该被抬到 partial。

    这是 KNOW 的边界行为：门槛设在 0.20 意味着"只擦到一条边"仍算没答到。
    若将来要放宽，改 COVERAGE_PARTIAL 并重跑 eval/run_holdout.py。
    """
    output = _build(
        ["partial", "missing", "missing", "missing"],
        specificity=4,
        reasoning=4,
        authenticity=3,
        clarity=3,
    )
    judgement = _score(output, ["a", "b", "c", "d"])
    assert judgement.verdict == "bad"
