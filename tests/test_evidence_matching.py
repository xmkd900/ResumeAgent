"""简历侧的假阴性回归：引用有排版差异时不能被丢掉。"""

from app.schemas.interview import ClaimDraft
from app.schemas.resume import DiagnosisResult, DimensionScore, IssueOut
from app.services.claim_extraction import _validate_claims
from app.services.diagnosis import _sanitize_quotes

RESUME = (
    "负责订单系统开发，使用 MySQL 与 Redis。\n"
    "主导 RBAC 权限中台，接入 5 条业务线。"
)


def _claim(quote: str, *, tags: list[str] | None = None) -> ClaimDraft:
    return ClaimDraft(
        claim_type="project",
        title="订单系统",
        evidence_quote=quote,
        tech_tags=tags if tags is not None else ["MySQL", "Redis"],
        confidence=0.9,
    )


def test_claim_evidence_with_punctuation_noise_is_recovered():
    """模型抄成半角逗号/少空格，不应把真实经历丢掉。"""
    claims = _validate_claims([_claim("负责订单系统开发,使用 MySQL 与 Redis")], RESUME)

    assert len(claims) == 1
    # 落库的引用必须是简历原文片段
    assert claims[0].evidence_quote == "负责订单系统开发，使用 MySQL 与 Redis"
    assert claims[0].tech_tags == ["MySQL", "Redis"]


def test_claim_evidence_fabricated_is_dropped():
    claims = _validate_claims([_claim("负责支付清结算系统的架构设计")], RESUME)
    assert claims == []


def test_claim_tags_tolerate_spacing_variants():
    resume = "使用 Spring Cloud 搭建微服务。"
    claim = _claim("使用 SpringCloud 搭建微服务", tags=["Spring Cloud"])
    claims = _validate_claims([claim], resume)

    assert len(claims) == 1
    assert claims[0].tech_tags == ["Spring Cloud"]


def _diagnosis(quote: str) -> DiagnosisResult:
    return DiagnosisResult(
        overall_score=70,
        summary="整体结构清楚，但缺少量化结果。",
        dimension_scores=[
            DimensionScore(name="项目深度", score=70),
            DimensionScore(name="技术广度", score=65),
            DimensionScore(name="表达结构", score=72),
        ],
        issues=[
            IssueOut(
                type="quantification",
                severity="high",
                dimension="成果量化",
                quote=quote,
                problem="缺少量化",
                rewritten="补上指标",
            )
        ],
    )


def test_diagnosis_quote_is_snapped_to_resume_text():
    result = _sanitize_quotes(_diagnosis("负责订单系统开发,使用 MySQL 与 Redis"), RESUME)

    issue = result.issues[0]
    assert issue.quote_verified is True
    assert issue.quote == "负责订单系统开发，使用 MySQL 与 Redis"


def test_diagnosis_fabricated_quote_is_flagged_not_silently_dropped():
    result = _sanitize_quotes(_diagnosis("负责支付清结算系统的架构设计"), RESUME)

    issue = result.issues[0]
    assert issue.quote == ""
    assert issue.quote_verified is False
    # 问题描述与改写仍然保留，用户仍能看到建议
    assert issue.problem == "缺少量化"
