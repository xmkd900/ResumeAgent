"""判卷口径 v3 的回归测试。

锁住三条底线：
1. 语义等价必须算覆盖——代码不能再拿"要点文本"去匹配"回答文本"；
2. 部分覆盖不能被当成"没答"；
3. 口头语不能成为扣分理由。
"""

import pytest

from app.core.config import settings
from app.schemas.interview import JudgeEvidence
from app.services.interview_judge import (
    JudgeError,
    JudgeOutput,
    PointVerdict,
    judge_answer,
    score_judgement,
)

ANSWER = (
    "这块我用的是 Cache Aside：写请求先更新数据库再删除缓存，读请求未命中回源并回填。"
    "延迟双删是兜主从延迟的，大概删两次、间隔几百毫秒；不过说实话我没做过特别严格的压测。"
)


def _points(*statuses: str, quotes: list[str] | None = None) -> list[PointVerdict]:
    quotes = quotes or [""] * len(statuses)
    return [
        PointVerdict(id=index, status=status, quote=quotes[index - 1])
        for index, status in enumerate(statuses, start=1)
    ]


def test_paraphrase_counts_as_covered():
    """要点写的是"先更新库再删缓存"，回答说"Cache Aside"，语义相同就该算命中。"""
    output = JudgeOutput(
        points=_points("covered", quotes=["写请求先更新数据库再删除缓存"]),
        specificity=20,
        reasoning=18,
        authenticity=12,
        clarity=9,
        depth="applied",
        feedback="讲清了一致性策略。",
    )

    result = score_judgement(
        output=output,
        expected_points=["说明缓存更新策略（先更新 DB 再删缓存，或延迟双删）"],
        answer=ANSWER,
    )

    assert result.hit_points == ["说明缓存更新策略（先更新 DB 再删缓存，或延迟双删）"]
    assert result.missing_points == []
    assert result.score >= 80


def test_partial_is_not_treated_as_missing():
    output = JudgeOutput(
        points=_points(
            "covered", "partial", quotes=["写请求先更新数据库再删除缓存", "延迟双删是兜主从延迟的"]
        ),
        specificity=18,
        reasoning=16,
        authenticity=10,
        clarity=8,
    )

    result = score_judgement(
        output=output,
        expected_points=["缓存更新策略", "如何验证一致性", "降级与补偿"],
        answer=ANSWER,
    )

    assert result.partial_points == ["如何验证一致性"]
    assert result.missing_points == ["降级与补偿"]
    # 覆盖分 = (1 + 0.5) / 3 → 有基础分，不是 1/3 的线性惩罚
    assert result.score >= 60


def test_quote_mismatch_downgrades_but_not_missing():
    """引用抄得不准：降级为部分覆盖，而不是判成"没答"。"""
    output = JudgeOutput(
        points=_points("covered", quotes=["这是一段回答里根本不存在的引用文字"]),
        specificity=20,
        reasoning=18,
        authenticity=12,
        clarity=9,
    )

    result = score_judgement(
        output=output,
        expected_points=["缓存更新策略"],
        answer=ANSWER,
    )

    assert result.hit_points == []
    assert result.partial_points == ["缓存更新策略"]
    assert result.missing_points == []
    assert result.score <= 70
    assert result.capped_by == "引用无法核实"


def test_hedging_words_do_not_cap_score():
    """正常口语（大概/说实话/没做过严格压测）不能成为扣分理由。"""
    output = JudgeOutput(
        points=_points(
            "covered", "covered", quotes=["写请求先更新数据库再删除缓存", "延迟双删是兜主从延迟的"]
        ),
        specificity=22,
        reasoning=20,
        authenticity=14,
        clarity=9,
        depth="applied",
    )

    result = score_judgement(
        output=output,
        expected_points=["缓存更新策略", "一致性保障手段"],
        answer=ANSWER,
    )

    assert result.score >= 80
    assert result.capped_by == ""
    assert result.hedging == []


def test_all_missing_is_capped():
    output = JudgeOutput(
        points=_points("missing", "missing"),
        specificity=6,
        reasoning=4,
        authenticity=3,
        clarity=6,
    )

    result = score_judgement(
        output=output,
        expected_points=["缓存更新策略", "一致性保障手段"],
        answer="这块我大概了解，但是具体没怎么做过。",
    )

    assert result.score <= 35
    assert result.hit_points == []


def test_declared_unknown_is_low_but_not_probed():
    output = JudgeOutput(
        points=_points("missing"),
        declared_unknown=True,
        probe_needed=True,
        feedback="坦诚说明没做过。",
    )

    result = score_judgement(
        output=output,
        expected_points=["分布式事务方案"],
        answer="这个我没做过，项目里还没到那个量级，真答不上来。",
    )

    assert result.score <= 36
    assert result.probe_needed is False
    assert result.declared_unknown is True


def test_short_answer_is_capped():
    result = score_judgement(
        output=JudgeOutput(points=_points("missing"), clarity=2),
        expected_points=["索引结构"],
        answer="不会。",
    )
    assert result.score <= 40


def test_unverified_quotes_cap_but_keep_partial():
    output = JudgeOutput(
        points=_points("covered", quotes=[""]),
        specificity=22,
        reasoning=20,
        authenticity=14,
        clarity=9,
    )

    result = score_judgement(
        output=output,
        expected_points=["缓存更新策略"],
        answer=ANSWER,
    )

    assert result.partial_points == ["缓存更新策略"]
    assert result.score <= 70
    assert result.missing_points == []


def test_point_results_are_traceable():
    output = JudgeOutput(
        points=_points("covered", "missing", quotes=["Cache Aside", ""]),
        specificity=20,
        reasoning=18,
        authenticity=12,
        clarity=9,
    )

    result = score_judgement(
        output=output,
        expected_points=["缓存更新策略", "一致性验证"],
        answer=ANSWER,
    )

    assert [row["status"] for row in result.point_results] == ["covered", "missing"]
    assert result.point_results[0]["verified"] is True
    assert result.point_results[0]["quote"]
    assert result.evidence and isinstance(result.evidence[0], JudgeEvidence)


def test_empty_expected_points_is_rejected_not_graded_as_bad():
    """没有评分要点时不能静默算成"所有要点缺失"。

    历史 bug：score_judgement 在 points 为空时跳过循环，covered/partial 恒为空，
    coverage 的 else 分支取到 0，随后触发「所有要点缺失」封顶 35 → 必判 bad。
    正确行为是入口显式报错，而不是给一个看似合理的坏分数。
    """
    output = JudgeOutput(
        specificity=22,
        reasoning=22,
        authenticity=14,
        clarity=9,
    )

    for empty_points in ([], ["", "   "], None):
        with pytest.raises(JudgeError) as exc:
            score_judgement(
                output=output,
                expected_points=empty_points,
                answer=ANSWER,
            )
        assert exc.value.status_code == 409
        assert "评分要点" in str(exc.value)


def test_judge_answer_rejects_empty_points_before_calling_model(monkeypatch):
    monkeypatch.setattr(settings, "LLM_API_KEY", "test-key")

    def boom(*args, **kwargs):
        raise AssertionError("要点为空时不应调用判卷模型")

    monkeypatch.setattr("app.services.interview_judge.chat", boom)

    with pytest.raises(JudgeError) as exc:
        judge_answer(
            question="Redis 缓存和数据库怎么保证一致？",
            expected_points=[],
            rubric={},
            answer=ANSWER,
        )
    assert exc.value.status_code == 409
