"""能力覆盖率的匹配口径：JD 大类名 vs 题库具体考点名。

背景（2026-12-08）：覆盖率曾报 48%，其中 8 场被算成 0%。
排查后发现不是模型没考，而是**名字对不上**：
JD 生成的 competency 是大类（「MySQL索引」「Java/Spring」），
题库能力项是具体考点（「联合索引」「索引结构」），字符串相等必然失败。

这里锁住三点：
1. 语义等价的大类能被正确映射（「MySQL索引」← 「联合索引」）；
2. 泛词不能跨组误命中（「高并发读」不能算成 Java 后端能力）；
3. 三档口径（精确/包含/映射）都要能算出来，不能只报一个数。
"""

from __future__ import annotations

import pytest

from eval.run_interview_metrics import COMPETENCY_GROUPS, mapped_hit, norm


def _asked(*names: str) -> dict[str, str]:
    return {norm(name): name for name in names}


class TestMappedHit:
    """大类名 → 已问能力项的映射。"""

    @pytest.mark.parametrize(
        ("must", "asked", "expect"),
        [
            # MySQL 索引：这几个具体考点都算覆盖
            ("MySQL索引", ("索引结构",), "索引结构"),
            ("MySQL索引", ("联合索引",), "联合索引"),
            ("MySQL索引", ("慢查询优化",), "慢查询优化"),
            # 缓存一致性
            ("缓存一致性", ("缓存异常",), "缓存异常"),
            ("缓存一致性", ("热 key",), "热 key"),
            # Redis / MySQL 大类
            ("Redis", ("缓存一致性",), "缓存一致性"),
            ("MySQL", ("慢查询优化",), "慢查询优化"),
            # Agent 方向
            ("Agent框架", ("编排模式",), "编排模式"),
        ],
    )
    def test_semantic_equivalent_matches(self, must, asked, expect):
        """语义等价的具体考点应算作覆盖了大类。"""
        assert mapped_hit(must, _asked(*asked)) == expect

    def test_must_name_itself_matches(self):
        """大类名本身被问到时也要算覆盖（如 must「系统设计」）。"""
        assert mapped_hit("系统设计", _asked("系统设计")) == "系统设计"

    @pytest.mark.parametrize(
        ("must", "asked"),
        [
            # 「高并发读」不是 Java 后端能力——「并发」这个泛词已从关键词表移除
            ("Java后端开发", ("高并发读",)),
            # 「MVCC」不是 MVC 分层
            ("Java/Spring", ("MVCC",)),
            # 完全无关的
            ("消息队列", ("原型链",)),
            ("RAG", ("垃圾回收",)),
        ],
    )
    def test_generic_word_no_false_positive(self, must, asked):
        """泛词或形近词不得跨组误命中。

        这几条都是实际踩过的坑：
        - 「并发」曾让「高并发读」点亮 Java 后端组
        - 「mvc」曾让「MVCC」点亮 Java/Spring 组
        """
        assert mapped_hit(must, _asked(*asked)) is None

    def test_unknown_group_returns_none(self):
        """关键词表里没有的大类不猜，返回 None 而不是瞎匹配。"""
        assert mapped_hit("完全不存在的考点", _asked("索引结构")) is None

    def test_empty_asked_returns_none(self):
        assert mapped_hit("MySQL索引", {}) is None


class TestGroupTable:
    """关键词表本身的健康度。"""

    def test_no_generic_short_words(self):
        """禁止出现会跨组误命中的超短泛词。

        「并发」「事务」「分布式」这类词曾被用作关键词，导致一个能力项
        同时点亮 5 个大类。这里把它们列为黑名单。
        """
        banned = {"并发", "事务", "分布式", "缓存", "索引", "架构", "设计"}
        offenders = [
            (group, word)
            for group, words in COMPETENCY_GROUPS.items()
            for word in words
            if word in banned
        ]
        assert not offenders, f"关键词表含过泛的词：{offenders}"

    def test_groups_are_non_empty(self):
        for group, words in COMPETENCY_GROUPS.items():
            assert words, f"{group} 的关键词为空"
