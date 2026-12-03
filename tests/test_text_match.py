"""引用定位与证据校验：容忍排版差异，但不放过编造。"""

from app.services.text_match import contains_phrase, locate_quote, normalize_phrase

RESUME = "负责订单系统开发，使用 MySQL 与 Redis。\n主导 RBAC 权限中台，接入 5 条业务线。"


def test_locates_quote_with_spacing_and_punctuation_noise():
    # 模型抄成半角逗号、少一个空格
    match = locate_quote("负责订单系统开发,使用 MySQL 与 Redis", RESUME)

    assert match.score >= 0.9
    assert match.text == "负责订单系统开发，使用 MySQL 与 Redis"


def test_locates_quote_with_small_typo():
    match = locate_quote("主导 RBAC 权限中台，接入5条业务线", RESUME)

    assert match.score >= 0.9
    assert "RBAC" in match.text


def test_rejects_fabricated_quote():
    match = locate_quote("负责支付清结算系统的架构设计", RESUME)

    assert match.score < 0.6
    assert match.text == ""


def test_short_quote_is_ignored():
    assert locate_quote("订单", RESUME).score == 0.0


def test_locates_quote_joined_by_ellipsis():
    # 模型把两段原文用省略号拼起来：省略号是"中间跳过"的语义标记，
    # 不能当排版噪声删掉后按连续文本匹配，否则会被判成"引用无法核实"
    match = locate_quote("负责订单系统开发……主导 RBAC 权限中台", RESUME)

    assert match.grounded
    assert "负责订单系统开发" in match.text
    assert "主导 RBAC 权限中台" in match.text


def test_ellipsis_quote_with_invented_segment_is_rejected():
    # 其中一段原文里没有：不能因为另一段真实就给通过
    match = locate_quote("负责订单系统开发……主导支付清结算中台", RESUME)

    assert not match.grounded


def test_phrase_normalization_handles_spacing_and_width():
    assert normalize_phrase("Spring Cloud") == normalize_phrase("springcloud")
    assert contains_phrase("我们用了 SpringCloud 做微服务", "Spring Cloud")
    assert not contains_phrase("我们用了 Dubbo", "Spring Cloud")
