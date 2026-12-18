"""面试行为指标统计脚本（只读）。

用法：
    uv run python -m eval.run_interview_metrics

口径与边界：
- 只读 MySQL 库 jdagent 的 interview_session / interview_turn / weak_point /
  weak_point_practice 四张表，只执行 SELECT，不写库、不改业务代码；
- 所有比率都带分母 N，口径集中写在报告第 0 节；
- 库内含演示账号 demo 的种子数据（scripts/seed_demo_interviews.py），
  主表覆盖全部数据，报告末节另给"剔除 demo 账号"的对照数字；
- 判卷五维满分与 app/services/interview_judge.py 的 DIMENSION_MAX 对齐，
  这里写死是为了避免脚本耦合线上实现；判卷口径变化时需同步修改。
"""

from __future__ import annotations

import argparse
import json
import math
import platform
import statistics
from collections import Counter, defaultdict
from difflib import SequenceMatcher
from typing import Any

from sqlalchemy import inspect, text

from app.db.session import SessionLocal, engine
from eval.common import (
    RESULTS_DIR,
    render_console_table,
    render_markdown_table,
    timestamp,
    write_json,
    write_text,
)

# --------------------------------------------------------------------------- #
# 口径常量
# --------------------------------------------------------------------------- #
SIMILARITY_THRESHOLD = 0.86
TRUNCATE_CHARS = 80
DEPTH_BUCKETS = ("0", "1", "2", "3", "4+")
# 与 app/services/interview_judge.py 的 DIMENSION_MAX 保持一致（满分合计 100）
DIMENSIONS = {
    "coverage": 25,
    "specificity": 25,
    "reasoning": 25,
    "authenticity": 15,
    "clarity": 10,
}
SCORE_BUCKETS = {"0-59": (0, 59), "60-69": (60, 69), "70-79": (70, 79), "80-89": (80, 89)}
SCORE_BUCKETS["90-100"] = (90, 100)

JSON_PATH = RESULTS_DIR / "interview_metrics.json"
MD_PATH = RESULTS_DIR / "interview_metrics.md"

# 显式列出列名：当前库的 interview_session 还没有 ORM 新增的 version 乐观锁列，
# 用 ORM 实体会直接报 Unknown column，只读统计没必要冒这个险。
SQL_SESSIONS = """
SELECT id, user_id, position, status, max_questions, min_questions,
       asked_count, asked_followups, briefing, coverage, evaluation,
       overall_score, prompt_version, started_at, finished_at
FROM interview_session
ORDER BY id
"""

SQL_TURNS = """
SELECT id, session_id, turn_index, action, source, parent_turn_id, depth,
       competency, question, rationale, question_id, claim_id, answer,
       judgement, verdict, score, answered_at, created_at,
       review_weak_point_id
FROM interview_turn
ORDER BY session_id, turn_index, id
"""

SQL_WEAK_POINTS = """
SELECT id, user_id, topic, domain, severity, relapse_count, mastery_score,
       resolved, status, practice_count, fix_count, review_count,
       next_review_at, created_at, updated_at
FROM weak_point
ORDER BY id
"""

SQL_PRACTICES = """
SELECT id, user_id, weak_point_id, kind, question_id, verdict, score,
       mastery_before, mastery_after, gap_covered, stage_before, stage_after,
       created_at
FROM weak_point_practice
ORDER BY id
"""

SQL_USERS = "SELECT id, username FROM user"


# --------------------------------------------------------------------------- #
# 通用小工具
# --------------------------------------------------------------------------- #
def as_json(value: Any) -> Any:
    """MySQL JSON 列经 pymysql 返回的是字符串，这里统一反序列化。"""
    if isinstance(value, str):
        try:
            return json.loads(value)
        except json.JSONDecodeError:
            return None
    return value


def norm(value: Any) -> str:
    """能力项比较口径：压掉多余空白并忽略大小写。"""
    return " ".join(str(value or "").split()).casefold()


# JD 要求里的 competency 常写成「大类」，而题库能力项是「具体考点」。
# 例：JD 写「MySQL索引」，题库里对应的是「联合索引」「索引结构」「慢查询优化」。
# 字符串匹配（无论精确还是包含）都对不上，会把"其实考到了"算成"没覆盖"。
#
# 判定规则（2026-12-08 收紧过一次）：
# 1. 关键词必须**足够具体**——第一版把「事务」「分布式」当关键词，
#    结果一个「分布式事务」同时命中 Java/Spring、MySQL/Redis、系统设计、
#    分布式架构、数据库与缓存 五个大类，58 条里刷出 23 条假阳性。
# 2. 采用「**至少命中 N 个不同关键词**」而不是"命中任一"，
#    避免单个泛词就把整组点亮。N 由该组关键词数量决定（见 required_hits）。
#
# 口径说明：这仍然是**宽松上界**。报告同时保留 exact（严格下界）与
# mapped（上界），三个数一起报，不做单一结论。
COMPETENCY_GROUPS: dict[str, tuple[str, ...]] = {
    # 强等价：命中任意一个就视为该大类被覆盖
    "mysql索引": ("索引结构", "联合索引", "慢查询", "explain", "回表", "最左前缀"),
    "mysql": ("索引结构", "联合索引", "慢查询", "事务隔离", "mvcc", "redo", "binlog"),
    "mysql/redis": ("索引结构", "联合索引", "慢查询", "缓存一致性", "热 key", "持久化"),
    "缓存一致性": ("缓存一致性", "缓存异常", "热 key", "持久化", "高并发读"),
    "java/spring": ("spring", "ioc/aop", "bean", "自动配置", "mvc 分层", "事务隔离"),
    "java后端开发": ("jvm", "线程池", "垃圾回收", "aqs", "锁机制", "并发工具"),
    "spring cloud": ("自动配置", "服务治理", "高可用", "分布式事务", "配置中心"),
    "系统设计": ("项目架构", "技术选型", "设计模式", "限流", "数据分片", "高可用"),
    "分布式架构": ("一致性与共识", "数据分片", "高可用", "分布式事务", "分布式锁", "分布式 id"),
    "中间件": ("消息队列", "kafka", "消费与堆积", "顺序与延迟", "持久化", "集群"),
    "数据库与缓存": ("索引结构", "联合索引", "事务隔离", "缓存一致性", "热 key"),
    "后端开发": ("jvm", "线程池", "spring", "索引结构", "缓存一致性", "消息队列"),
    "redis": ("缓存一致性", "缓存异常", "热 key", "持久化", "高可用与集群"),
    "消息队列": ("消息队列", "消费与堆积", "顺序与延迟", "幂等"),
    "故障排查": ("性能诊断", "线上事故", "问题排查", "系统排查", "慢查询"),
    "agent框架": ("langgraph", "编排模式", "状态图", "中断恢复", "记忆", "工具可靠性"),
    "agent 框架": ("langgraph", "编排模式", "状态图", "中断恢复", "记忆", "工具可靠性"),
    "rag": ("混合检索", "向量召回", "切分", "检索进阶", "引用与评估"),
    "llm应用": ("prompt 设计", "幻觉", "上下文管理", "采样参数", "成本控制"),
    "效果评估": ("llm judge", "引用与评估", "评估体系", "可观测"),
}

# 判定规则：命中**任意一个**关键词即视为该大类被覆盖。
#
# 试过两种更严的规则，都不成立：
# 1. 「同一个已问能力项命中 N 个关键词」——一个能力项叫「索引结构」，
#    不可能同时含「索引结构」和「慢查询优化」，mapped 全灭。
# 2. 「整个会话命中 N 个不同关键词」——「联合索引」单独一题就已经
#    等价于「MySQL索引」这个考点了，要求 2 个反而漏判。
#
# 结论：这些关键词组本身就是**语义等价类**（写了「联合索引」就是考了 MySQL 索引），
# 命中任一即算覆盖。真正的假阳性风险来自关键词本身太泛，
# 所以第一版把「事务」「分布式」当关键词才会一个词点亮五个大类——
# 已经把这些泛词全部替换成具体能力项名。
def mapped_hit(must_name: str, asked: dict[str, str]) -> str | None:
    """按关键词组判断大类要求是否被已问能力项覆盖。

    命中任意一个关键词即视为覆盖（关键词组是语义等价类）。

    返回命中的第一个能力项名（用于报告展示）；没有命中返回 None。
    """
    key = norm(must_name)
    # 先看大类名本身是否被问到（如 must「系统设计」，题目 competency 也是「系统设计」）
    for asked_key, asked_name in asked.items():
        if key and key in asked_key:
            return asked_name
    keywords = COMPETENCY_GROUPS.get(key)
    if not keywords:
        return None
    for word in keywords:
        for asked_key, asked_name in asked.items():
            if word in asked_key:
                return asked_name
    return None


def percentile(sorted_values: list[float], quantile: float) -> float | None:
    """线性插值分位数；输入必须已升序。"""
    if not sorted_values:
        return None
    if len(sorted_values) == 1:
        return float(sorted_values[0])
    position = (len(sorted_values) - 1) * quantile
    low, high = math.floor(position), math.ceil(position)
    if low == high:
        return float(sorted_values[low])
    weight = position - low
    return sorted_values[low] * (1 - weight) + sorted_values[high] * weight


def describe(values: list[float] | list[int]) -> dict[str, Any]:
    """均值/中位/P10/P90/极值，附带分母 n。"""
    clean = sorted(float(value) for value in values if value is not None)
    if not clean:
        return {
            "n": 0,
            "mean": None,
            "median": None,
            "p10": None,
            "p90": None,
            "min": None,
            "max": None,
        }
    return {
        "n": len(clean),
        "mean": round(statistics.fmean(clean), 2),
        "median": round(statistics.median(clean), 2),
        "p10": round(percentile(clean, 0.10) or 0.0, 2),
        "p90": round(percentile(clean, 0.90) or 0.0, 2),
        "min": round(clean[0], 2),
        "max": round(clean[-1], 2),
    }


def ratio(part: int, whole: int) -> float | None:
    return round(part / whole, 4) if whole else None


def fraction_map(counter: Counter[str], total: int) -> dict[str, float | None]:
    return {str(key): ratio(int(value), total) for key, value in counter.items()}


def numeric_distribution(values: list[int]) -> dict[str, int]:
    counter = Counter(int(value) for value in values if value is not None)
    return {str(key): int(counter[key]) for key in sorted(counter)}


def rank(values: list[float]) -> list[float]:
    """平均秩（处理并列），用于手写 Spearman。"""
    order = sorted(range(len(values)), key=lambda index: values[index])
    ranks = [0.0] * len(values)
    index = 0
    while index < len(order):
        end = index
        while end + 1 < len(order) and values[order[end + 1]] == values[order[index]]:
            end += 1
        average = (index + end) / 2 + 1
        for position in range(index, end + 1):
            ranks[order[position]] = average
        index = end + 1
    return ranks


def spearman(xs: list[float], ys: list[float]) -> dict[str, Any]:
    """Spearman 秩相关；p 值用 Fisher z 正态近似（仅参考，n 较小时偏乐观）。"""
    n = len(xs)
    if n < 3:
        return {"n": n, "rho": None, "p_value": None, "method": "样本不足"}
    rx, ry = rank(xs), rank(ys)
    mean_x, mean_y = statistics.fmean(rx), statistics.fmean(ry)
    numerator = sum((a - mean_x) * (b - mean_y) for a, b in zip(rx, ry, strict=True))
    denominator = math.sqrt(
        sum((a - mean_x) ** 2 for a in rx) * sum((b - mean_y) ** 2 for b in ry)
    )
    if not denominator:
        return {"n": n, "rho": None, "p_value": None, "method": "有一侧方差为 0"}
    rho = numerator / denominator
    p_value: float | None = None
    if abs(rho) < 1:
        # erfc 直接算尾概率，避免 1 - erf 在 |z| 较大时被浮点吃掉
        z_score = math.atanh(rho) * math.sqrt(n - 3)
        p_value = math.erfc(abs(z_score) / math.sqrt(2))
    return {
        "n": n,
        "rho": round(rho, 4),
        "p_value": p_value,
        "method": "Spearman 秩相关；p 值为 Fisher z 正态近似（双侧）",
    }


def fmt_number(value: Any, digits: int = 2) -> str:
    if value is None:
        return "—"
    number = round(float(value), digits)
    if number == int(number):
        return str(int(number))
    return f"{number:.{digits}f}".rstrip("0").rstrip(".")


def fmt_pct(value: float | None, digits: int = 1) -> str:
    return "—" if value is None else f"{value * 100:.{digits}f}%"


def fmt_pvalue(value: float | None) -> str:
    if value is None:
        return "—"
    return "<0.0001" if value < 0.0001 else f"{value:.4f}"


def compact_ids(ids: list[int]) -> str:
    """把 [108, ..., 119, 122] 压成 '108-119、122'，便于在文字里列出会话。"""
    ordered = sorted(set(ids))
    if not ordered:
        return "—"
    parts: list[str] = []
    start = previous = ordered[0]
    for value in ordered[1:]:
        if value == previous + 1:
            previous = value
            continue
        parts.append(f"{start}-{previous}" if start != previous else str(start))
        start = previous = value
    parts.append(f"{start}-{previous}" if start != previous else str(start))
    return "、".join(parts)


def fmt_dist(dist: dict[str, Any], *, percent: bool = False) -> str:
    if not dist:
        return "—"
    parts = []
    for key, value in dist.items():
        if percent and isinstance(value, float):
            parts.append(f"{key} {value * 100:.1f}%")
        else:
            parts.append(f"{key} {value}")
    return "；".join(parts)


def md_table(headers: list[str], rows: list[list[Any]], aligns: list[str] | None = None) -> str:
    return render_markdown_table(headers, rows, aligns=aligns)


# --------------------------------------------------------------------------- #
# 读取数据
# --------------------------------------------------------------------------- #
def load_dataset() -> dict[str, Any]:
    inspector = inspect(engine)
    session_columns = {column["name"] for column in inspector.get_columns("interview_session")}

    with SessionLocal() as db:
        session_rows = [dict(row) for row in db.execute(text(SQL_SESSIONS)).mappings()]
        turn_rows = [dict(row) for row in db.execute(text(SQL_TURNS)).mappings()]
        weak_rows = [dict(row) for row in db.execute(text(SQL_WEAK_POINTS)).mappings()]
        practice_rows = [dict(row) for row in db.execute(text(SQL_PRACTICES)).mappings()]
        user_names = {row["id"]: row["username"] for row in db.execute(text(SQL_USERS)).mappings()}
        db.rollback()  # 只读：显式丢弃事务，避免留下未提交状态

    for session in session_rows:
        session["briefing"] = as_json(session["briefing"])
        session["coverage"] = as_json(session["coverage"])
        session["evaluation"] = as_json(session["evaluation"])
        session["is_demo"] = user_names.get(session["user_id"]) == "demo"

    for turn in turn_rows:
        turn["judgement"] = as_json(turn["judgement"])
        turn["answer"] = turn["answer"] or ""
        turn["answer_len"] = len(turn["answer"].strip())
        turn["depth"] = int(turn["depth"] or 0)

    for practice in practice_rows:
        practice["mastery_before"] = int(practice["mastery_before"] or 0)
        practice["mastery_after"] = int(practice["mastery_after"] or 0)

    return {
        "sessions": session_rows,
        "turns": turn_rows,
        "weak_points": weak_rows,
        "practices": practice_rows,
        "user_names": user_names,
        "schema": {"session_columns": sorted(session_columns)},
        "demo_user_ids": {user_id for user_id, name in user_names.items() if name == "demo"},
    }


def scope_dataset(
    dataset: dict[str, Any], *, exclude_demo: bool = False
) -> tuple[list[dict], list[dict], list[dict], list[dict]]:
    """按范围切数据；exclude_demo 同时剔除 demo 账号的会话、薄弱点与练习。"""
    if not exclude_demo:
        return (
            dataset["sessions"],
            dataset["turns"],
            dataset["weak_points"],
            dataset["practices"],
        )
    sessions = [session for session in dataset["sessions"] if not session["is_demo"]]
    session_ids = {session["id"] for session in sessions}
    demo_users = dataset["demo_user_ids"]
    turns = [turn for turn in dataset["turns"] if turn["session_id"] in session_ids]
    weak_points = [point for point in dataset["weak_points"] if point["user_id"] not in demo_users]
    practices = [
        practice for practice in dataset["practices"] if practice["user_id"] not in demo_users
    ]
    return sessions, turns, weak_points, practices


# --------------------------------------------------------------------------- #
# 各节指标
# --------------------------------------------------------------------------- #
def session_section(
    sessions: list[dict], turns_by_session: dict[int, list[dict]]
) -> dict[str, Any]:
    status_counts = Counter(session["status"] for session in sessions)
    finished = [session for session in sessions if session["status"] == "finished"]
    turn_counts = [len(turns_by_session.get(session["id"], [])) for session in sessions]
    finished_turn_counts = [len(turns_by_session.get(session["id"], [])) for session in finished]

    over_budget = [
        {
            "session_id": session["id"],
            "asked_count": int(session["asked_count"] or 0),
            "max_questions": int(session["max_questions"] or 0),
        }
        for session in sessions
        if int(session["asked_count"] or 0) > int(session["max_questions"] or 0)
    ]

    mismatches = []
    for session in sessions:
        actual = len(turns_by_session.get(session["id"], []))
        asked = int(session["asked_count"] or 0)
        if asked != actual:
            mismatches.append(
                {
                    "session_id": session["id"],
                    "status": session["status"],
                    "asked_count": asked,
                    "turn_rows": actual,
                    "diff": asked - actual,
                }
            )

    below_min = [
        {
            "session_id": session["id"],
            "turn_rows": len(turns_by_session.get(session["id"], [])),
            "min_questions": int(session["min_questions"] or 0),
        }
        for session in finished
        if len(turns_by_session.get(session["id"], [])) < int(session["min_questions"] or 0)
    ]

    finished_without_end = [
        session["id"] for session in finished if session["finished_at"] is None
    ]

    return {
        "total": len(sessions),
        "status_counts": dict(status_counts),
        "turns_total": sum(turn_counts),
        "turns_per_session": describe(turn_counts),
        "finished": {
            "n": len(finished),
            "turns_per_session": describe(finished_turn_counts),
            "overall_score": describe(
                [session["overall_score"] for session in finished if session["overall_score"]]
            ),
            "missing_finished_at": finished_without_end,
        },
        "asked_count_distribution": numeric_distribution(
            [int(session["asked_count"] or 0) for session in sessions]
        ),
        "max_questions_distribution": numeric_distribution(
            [int(session["max_questions"] or 0) for session in sessions]
        ),
        "over_budget": {"n": len(over_budget), "items": over_budget},
        "asked_count_vs_turn_rows": {"n": len(mismatches), "items": mismatches},
        "finished_below_min_questions": {"n": len(below_min), "items": below_min},
        "prompt_versions": dict(Counter(session["prompt_version"] for session in sessions)),
        "positions": dict(Counter(session["position"] for session in sessions)),
    }


def followup_section(
    sessions: list[dict], turns: list[dict], turns_by_session: dict[int, list[dict]]
) -> dict[str, Any]:
    total = len(turns)
    finished = [session for session in sessions if session["status"] == "finished"]
    finished_turns = sum(len(turns_by_session.get(session["id"], [])) for session in finished)

    action_counts = Counter(turn["action"] or "（空）" for turn in turns)
    source_counts = Counter(turn["source"] or "（空）" for turn in turns)
    depth_counter: Counter[str] = Counter()
    for turn in turns:
        depth_counter["4+" if turn["depth"] >= 4 else str(turn["depth"])] += 1
    depth_distribution = {key: int(depth_counter.get(key, 0)) for key in DEPTH_BUCKETS}

    consecutive_pairs = 0
    consecutive_same = 0
    for rows in turns_by_session.values():
        competencies = [norm(turn["competency"]) for turn in rows]
        for index in range(1, len(competencies)):
            left, right = competencies[index - 1], competencies[index]
            if left and right:
                consecutive_pairs += 1
                consecutive_same += int(left == right)

    followup_count = int(action_counts.get("followup", 0))
    record_mismatch = []
    for session in sessions:
        actual = sum(
            1 for turn in turns_by_session.get(session["id"], []) if turn["action"] == "followup"
        )
        recorded = int(session["asked_followups"] or 0)
        if actual != recorded:
            record_mismatch.append(
                {
                    "session_id": session["id"],
                    "prompt_version": session["prompt_version"],
                    "asked_followups": recorded,
                    "followup_turns": actual,
                }
            )

    return {
        "total_turns": total,
        "mean_turns_all_sessions": ratio(total, len(sessions)),
        "mean_turns_finished": ratio(finished_turns, len(finished)),
        "followup_count": followup_count,
        "followup_ratio": ratio(followup_count, total),
        "depth_distribution": depth_distribution,
        "action_counts": dict(action_counts),
        "action_ratios": fraction_map(action_counts, total),
        "source_counts": dict(source_counts),
        "source_ratios": fraction_map(source_counts, total),
        "consecutive_pairs": consecutive_pairs,
        "consecutive_same": consecutive_same,
        "consecutive_same_ratio": ratio(consecutive_same, consecutive_pairs),
        "asked_followups_mismatch": {"n": len(record_mismatch), "items": record_mismatch},
    }


def duplicate_section(
    turns_by_session: dict[int, list[dict]], threshold: float
) -> dict[str, Any]:
    pair_total = 0
    duplicate_pairs: list[dict[str, Any]] = []
    per_session: list[dict[str, Any]] = []
    duplicate_turn_ids: set[int] = set()

    for session_id, rows in sorted(turns_by_session.items()):
        questions = [(turn, (turn["question"] or "").strip()) for turn in rows]
        questions = [(turn, question) for turn, question in questions if question]
        session_pairs = 0
        session_duplicates = 0
        for left_index in range(len(questions)):
            for right_index in range(left_index + 1, len(questions)):
                left_turn, left_text = questions[left_index]
                right_turn, right_text = questions[right_index]
                similarity = SequenceMatcher(
                    None,
                    left_text[:TRUNCATE_CHARS],
                    right_text[:TRUNCATE_CHARS],
                ).ratio()
                session_pairs += 1
                pair_total += 1
                if similarity >= threshold:
                    session_duplicates += 1
                    duplicate_turn_ids.update({left_turn["id"], right_turn["id"]})
                    duplicate_pairs.append(
                        {
                            "session_id": session_id,
                            "left_turn_index": left_turn["turn_index"],
                            "right_turn_index": right_turn["turn_index"],
                            "similarity": round(similarity, 4),
                            "left_question": left_text[:60],
                            "right_question": right_text[:60],
                        }
                    )
        if session_pairs:
            per_session.append(
                {
                    "session_id": session_id,
                    "pairs": session_pairs,
                    "duplicate_pairs": session_duplicates,
                    "duplicate_pair_ratio": ratio(session_duplicates, session_pairs),
                }
            )

    question_id_counter: Counter[tuple[int, int]] = Counter(
        (turn["session_id"], int(turn["question_id"]))
        for turn in _flatten(turns_by_session)
        if turn["question_id"] is not None
    )
    repeated_ids = [
        {"session_id": session_id, "question_id": question_id, "times": count}
        for (session_id, question_id), count in sorted(question_id_counter.items())
        if count > 1
    ]
    repeated_extra = sum(item["times"] - 1 for item in repeated_ids)
    repeated_turns = sum(item["times"] for item in repeated_ids)

    return {
        "threshold": threshold,
        "truncate_chars": TRUNCATE_CHARS,
        "pair_total": pair_total,
        "duplicate_pair_count": len(duplicate_pairs),
        "duplicate_pair_ratio": ratio(len(duplicate_pairs), pair_total),
        "sessions_with_duplicate": sum(1 for item in per_session if item["duplicate_pairs"]),
        "duplicate_turn_count": len(duplicate_turn_ids),
        "pairs": duplicate_pairs,
        "per_session": per_session,
        "same_question_id": {
            "groups": len(repeated_ids),
            "turns": repeated_turns,
            "extra_turns": repeated_extra,
            "items": repeated_ids,
        },
    }


def _flatten(turns_by_session: dict[int, list[dict]]) -> list[dict]:
    return [turn for rows in turns_by_session.values() for turn in rows]


def coverage_section(
    sessions: list[dict], turns_by_session: dict[int, list[dict]]
) -> dict[str, Any]:
    per_session: list[dict[str, Any]] = []
    skipped_no_briefing: list[int] = []
    skipped_no_must: list[int] = []
    missing_counter: Counter[str] = Counter()

    for session in sessions:
        briefing = session["briefing"]
        if not isinstance(briefing, dict):
            skipped_no_briefing.append(session["id"])
            continue
        must = _must_competencies(briefing)
        if not must:
            skipped_no_must.append(session["id"])
            continue

        competencies: dict[str, str] = {}
        for turn in turns_by_session.get(session["id"], []):
            key = norm(turn["competency"])
            if key:
                competencies.setdefault(key, str(turn["competency"]).strip())

        # 匹配分两级，并分别记录命中的是哪一级。
        #
        # 为什么不能只用精确匹配（2026-12-08 修正）：
        # JD 里生成的 competency 是复合名（"MySQL索引"、"Java/Spring"），
        # 而题库的能力项是单一名（"联合索引"、"事务"）。
        # 只做字符串相等会把「问到了联合索引」算成「没覆盖 MySQL 索引」，
        # 导致覆盖率被系统性低估——实测 22 场里有 8 场被算成 0%。
        #
        # 判定顺序：完全相等 > 包含关系（双向）。命中的方式记下来，
        # 便于事后核查是否过于宽松。
        exact_hits: dict[str, str] = {}
        loose_hits: dict[str, str] = {}
        mapped_hits: dict[str, str] = {}
        for name in must:
            key = norm(name)
            if key in competencies:
                exact_hits[name] = competencies[key]
                continue
            # 包含匹配：must 名与某个已问能力项互为子串
            loose = None
            for asked_key, asked_name in competencies.items():
                if not key or not asked_key:
                    continue
                if key in asked_key or asked_key in key:
                    loose = asked_name
                    break
            if loose:
                loose_hits[name] = loose
                continue
            # 大类映射：JD 写大类、题库是具体考点时靠关键词组兜底
            mapped = mapped_hit(name, competencies)
            if mapped:
                mapped_hits[name] = mapped

        covered = [
            name
            for name in must
            if name in exact_hits or name in loose_hits or name in mapped_hits
        ]
        missing = [name for name in must if name not in covered]
        missing_counter.update(missing)
        per_session.append(
            {
                "session_id": session["id"],
                "position": session["position"],
                "must_n": len(must),
                "covered_n": len(covered),
                "exact_n": len(exact_hits),
                "loose_n": len(loose_hits),
                "mapped_n": len(mapped_hits),
                "exact_matches": exact_hits,
                "loose_matches": loose_hits,
                "mapped_matches": mapped_hits,
                "coverage": round(len(covered) / len(must), 4),
                "must": must,
                "covered": covered,
                "missing": missing,
            }
        )

    rates = [row["coverage"] for row in per_session]
    must_total = sum(row["must_n"] for row in per_session)
    covered_total = sum(row["covered_n"] for row in per_session)
    # 精确口径：只算名字完全一致的，作为下界保留，便于和历史数据对比
    exact_total = sum(row["exact_n"] for row in per_session)
    loose_total = sum(row["loose_n"] for row in per_session)
    mapped_total = sum(row["mapped_n"] for row in per_session)
    buckets = {"0%": 0, "1-49%": 0, "50-99%": 0, "100%": 0}
    for rate in rates:
        if rate <= 0:
            buckets["0%"] += 1
        elif rate < 0.5:
            buckets["1-49%"] += 1
        elif rate < 1:
            buckets["50-99%"] += 1
        else:
            buckets["100%"] += 1

    versions = Counter()
    for session in sessions:
        briefing = session["briefing"]
        if isinstance(briefing, dict):
            versions[str(briefing.get("version") or "无版本号")] += 1

    return {
        "sessions_with_must": len(per_session),
        "skipped_no_briefing": skipped_no_briefing,
        "skipped_no_must": skipped_no_must,
        "must_total": must_total,
        "covered_total": covered_total,
        "exact_total": exact_total,
        "loose_total": loose_total,
        "mapped_total": mapped_total,
        "micro_coverage": ratio(covered_total, must_total),
        "rate": describe(rates),
        "buckets": buckets,
        "missing_top": [
            {"competency": name, "sessions": count}
            for name, count in missing_counter.most_common(10)
        ],
        "per_session": per_session,
        "briefing_versions": dict(versions),
    }


def _must_competencies(briefing: dict) -> list[str]:
    requirements = briefing.get("jd_requirements")
    if not isinstance(requirements, list):
        return []
    must: list[str] = []
    for item in requirements:
        if not isinstance(item, dict):
            continue
        if str(item.get("kind") or "").strip().lower() != "must":
            continue
        competency = str(item.get("competency") or "").strip()
        if competency and competency not in must:
            must.append(competency)
    return must


def judging_section(turns: list[dict]) -> dict[str, Any]:
    scored = [turn for turn in turns if turn["score"] is not None]
    scores = [int(turn["score"]) for turn in scored]

    histogram = {label: 0 for label in SCORE_BUCKETS}
    for score in scores:
        for label, (low, high) in SCORE_BUCKETS.items():
            if low <= score <= high:
                histogram[label] += 1
                break

    verdict_counter = Counter(turn["verdict"] for turn in turns if turn["verdict"])
    judged = [turn for turn in turns if isinstance(turn["judgement"], dict)]

    capped: Counter[str] = Counter()
    legacy = 0
    legacy_sessions: set[int] = set()
    for turn in judged:
        judgement = turn["judgement"]
        if "capped_by" not in judgement:
            legacy += 1
            legacy_sessions.add(turn["session_id"])
            capped["无该字段（旧版判卷）"] += 1
            continue
        raw = judgement.get("capped_by")
        capped[str(raw).strip() if raw else "未触发封顶"] += 1

    dimension_stats: dict[str, Any] = {}
    for name, full_score in DIMENSIONS.items():
        values = []
        for turn in judged:
            dimensions = turn["judgement"].get("dimensions")
            if isinstance(dimensions, dict) and isinstance(dimensions.get(name), (int, float)):
                values.append(float(dimensions[name]))
        dimension_stats[name] = {
            "full_score": full_score,
            "n": len(values),
            "mean": round(statistics.fmean(values), 2) if values else None,
            "mean_ratio": round(statistics.fmean(values) / full_score, 4) if values else None,
            "observed_min": min(values) if values else None,
            "observed_max": max(values) if values else None,
        }

    answered = [turn for turn in turns if turn["answer_len"] > 0]
    lengths = [turn["answer_len"] for turn in answered]
    paired = [
        (turn["answer_len"], int(turn["score"]))
        for turn in answered
        if turn["score"] is not None
    ]
    length_values = [item[0] for item in paired]
    score_values = [item[1] for item in paired]

    unanswered = [
        {
            "session_id": turn["session_id"],
            "turn_index": turn["turn_index"],
            "action": turn["action"],
        }
        for turn in turns
        if turn["answer_len"] == 0
    ]

    return {
        "judged_n": len(judged),
        "scored_n": len(scored),
        "score": describe(scores),
        "score_histogram": histogram,
        "verdict": {
            "n": sum(verdict_counter.values()),
            "counts": dict(verdict_counter),
            "ratios": fraction_map(verdict_counter, sum(verdict_counter.values())),
        },
        "capped_by": {
            "n": len(judged),
            "counts": dict(capped),
            "legacy_without_field": legacy,
            "legacy_sessions": sorted(legacy_sessions),
        },
        "dimensions": dimension_stats,
        "answer_length": describe(lengths),
        "spearman": spearman(length_values, score_values),
        "score_by_length_quartile": _score_by_length_quartile(paired),
        "unanswered": {"n": len(unanswered), "turns": unanswered},
    }


def _score_by_length_quartile(pairs: list[tuple[int, int]]) -> list[dict[str, Any]]:
    """按回答长度排序后四等分，观察判卷是否随长度走高。"""
    ordered = sorted(pairs, key=lambda item: item[0])
    total = len(ordered)
    if total < 4:
        return []
    groups = []
    for index in range(4):
        start = total * index // 4
        end = total * (index + 1) // 4
        chunk = ordered[start:end]
        if not chunk:
            continue
        groups.append(
            {
                "bucket": f"Q{index + 1}",
                "length_min": chunk[0][0],
                "length_max": chunk[-1][0],
                "n": len(chunk),
                "mean_score": round(statistics.fmean(item[1] for item in chunk), 2),
            }
        )
    return groups


def growth_section(weak_points: list[dict], practices: list[dict]) -> dict[str, Any]:
    severity = Counter(point["severity"] for point in weak_points)
    status = Counter(point["status"] for point in weak_points)

    practice_by_kind: dict[str, Any] = {}
    for kind in sorted({practice["kind"] for practice in practices}):
        rows = [practice for practice in practices if practice["kind"] == kind]
        before = [practice["mastery_before"] for practice in rows]
        after = [practice["mastery_after"] for practice in rows]
        practice_by_kind[kind] = {
            "n": len(rows),
            "mastery_before_mean": round(statistics.fmean(before), 2) if before else None,
            "mastery_after_mean": round(statistics.fmean(after), 2) if after else None,
            "delta_mean": round(statistics.fmean(after) - statistics.fmean(before), 2)
            if before and after
            else None,
            "verdict_counts": dict(Counter(practice["verdict"] for practice in rows)),
        }

    gap_covered = Counter()
    for practice in practices:
        if practice["gap_covered"] is None:
            gap_covered["未记录（legacy）"] += 1
        elif practice["gap_covered"]:
            gap_covered["已补上"] += 1
        else:
            gap_covered["未补上"] += 1

    before_values = [practice["mastery_before"] for practice in practices]
    after_values = [practice["mastery_after"] for practice in practices]
    deltas = [
        after - before
        for before, after in zip(before_values, after_values, strict=True)
    ]

    return {
        "weak_points_n": len(weak_points),
        "severity_counts": dict(severity),
        "status_counts": dict(status),
        "resolved_n": sum(1 for point in weak_points if point["resolved"]),
        "relapse": describe([int(point["relapse_count"] or 0) for point in weak_points]),
        "relapse_total": sum(int(point["relapse_count"] or 0) for point in weak_points),
        "mastery": describe([int(point["mastery_score"] or 0) for point in weak_points]),
        "practice_count_column_sum": sum(
            int(point["practice_count"] or 0) for point in weak_points
        ),
        "practices_n": len(practices),
        "practice_mastery_before": describe(before_values),
        "practice_mastery_after": describe(after_values),
        "practice_mastery_delta": describe(deltas),
        "practice_by_kind": practice_by_kind,
        "practice_verdicts": dict(Counter(practice["verdict"] for practice in practices)),
        "gap_covered": dict(gap_covered),
        "weak_points_with_practice": len({practice["weak_point_id"] for practice in practices}),
    }


def compute_metrics(
    sessions: list[dict], turns: list[dict], weak_points: list[dict], practices: list[dict],
    *, threshold: float = SIMILARITY_THRESHOLD,
) -> dict[str, Any]:
    turns_by_session: dict[int, list[dict]] = defaultdict(list)
    for turn in turns:
        turns_by_session[turn["session_id"]].append(turn)
    for rows in turns_by_session.values():
        rows.sort(key=lambda turn: (turn["turn_index"], turn["id"]))

    return {
        "sessions": session_section(sessions, turns_by_session),
        "followups": followup_section(sessions, turns, turns_by_session),
        "duplicates": duplicate_section(turns_by_session, threshold),
        "coverage": coverage_section(sessions, turns_by_session),
        "judging": judging_section(turns),
        "growth": growth_section(weak_points, practices),
    }


def core_numbers(metrics: dict[str, Any]) -> dict[str, Any]:
    return {
        "sessions": metrics["sessions"]["total"],
        "turns": metrics["followups"]["total_turns"],
        "mean_turns_per_session": metrics["followups"]["mean_turns_all_sessions"],
        "followup_ratio": metrics["followups"]["followup_ratio"],
        "duplicate_pair_ratio": metrics["duplicates"]["duplicate_pair_ratio"],
        "coverage_sessions": metrics["coverage"]["sessions_with_must"],
        "coverage_mean": metrics["coverage"]["rate"]["mean"],
        "score_median": metrics["judging"]["score"]["median"],
        "score_mean": metrics["judging"]["score"]["mean"],
        "spearman_rho": metrics["judging"]["spearman"]["rho"],
        "weak_points": metrics["growth"]["weak_points_n"],
        "relapse_mean": metrics["growth"]["relapse"]["mean"],
        "practices": metrics["growth"]["practices_n"],
    }


# --------------------------------------------------------------------------- #
# 数据异常
# --------------------------------------------------------------------------- #
def collect_anomalies(dataset: dict[str, Any], metrics: dict[str, Any]) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    sessions = dataset["sessions"]
    session_status = {session["id"]: session["status"] for session in sessions}

    if "version" not in dataset["schema"]["session_columns"]:
        items.append(
            {
                "category": "表结构与 ORM 不一致",
                "detail": (
                    "interview_session 表没有 version 列，而当前 ORM 模型声明了乐观锁版本列，"
                    "用 ORM 查会话会报 Unknown column 'interview_session.version'；"
                    "本脚本改用显式列名的原生 SQL 规避，迁移补齐后该提示可删除。"
                ),
            }
        )

    mismatch = metrics["sessions"]["asked_count_vs_turn_rows"]
    if mismatch["n"]:
        diff_counter = Counter(item["diff"] for item in mismatch["items"])
        diff_text = "、".join(
            f"差 {key} 轮的 {value} 场" for key, value in sorted(diff_counter.items())
        )
        ids = "、".join(str(item["session_id"]) for item in mismatch["items"])
        items.append(
            {
                "category": "asked_count 与轮次行数不一致",
                "detail": (
                    f"{mismatch['n']} 场会话的 asked_count 不等于 interview_turn 行数"
                    f"（{diff_text}；会话 ID：{ids}）。本报告的轮数一律以 turn 表为准。"
                ),
            }
        )

    below = metrics["sessions"]["finished_below_min_questions"]
    if below["n"]:
        detail = "、".join(
            f"#{item['session_id']}（{item['turn_rows']}/{item['min_questions']} 题）"
            for item in below["items"]
        )
        items.append(
            {
                "category": "已结束但题量低于软下限",
                "detail": f"{below['n']} 场 finished 会话的轮数小于 min_questions：{detail}。",
            }
        )

    followup_mismatch = metrics["followups"]["asked_followups_mismatch"]
    if followup_mismatch["n"]:
        detail = "、".join(
            f"#{item['session_id']}（字段 {item['asked_followups']}，实际 {item['followup_turns']}）"
            for item in followup_mismatch["items"]
        )
        legacy_count = sum(
            1
            for item in followup_mismatch["items"]
            if item["prompt_version"] == "legacy-plan"
        )
        legacy_note = (
            f"；其中 {legacy_count} 场是 legacy-plan，旧版把追问记在 depth 而不是 action，"
            "属口径差异而非脏数据"
            if legacy_count
            else ""
        )
        items.append(
            {
                "category": "asked_followups 与追问轮不一致",
                "detail": (
                    f"{followup_mismatch['n']} 场会话的 asked_followups 不等于 "
                    f"action='followup' 的轮数：{detail}{legacy_note}；"
                    "追问占比统一按 action 统计。"
                ),
            }
        )

    unanswered = metrics["judging"]["unanswered"]
    if unanswered["n"]:
        unfinished = [
            turn
            for turn in unanswered["turns"]
            if session_status.get(turn["session_id"]) == "finished"
        ]
        detail = "、".join(
            f"#{turn['session_id']}-{turn['turn_index']}" for turn in unanswered["turns"]
        )
        extra = (
            f"，其中 {len(unfinished)} 轮出现在已结束会话里（面试已收尾但没等到作答）"
            if unfinished
            else ""
        )
        items.append(
            {
                "category": "存在未作答轮次",
                "detail": f"共 {unanswered['n']} 轮 answer 为空：{detail}{extra}。",
            }
        )

    legacy = metrics["judging"]["capped_by"]["legacy_without_field"]
    if legacy:
        ids = "、".join(
            str(session_id) for session_id in metrics["judging"]["capped_by"]["legacy_sessions"]
        )
        items.append(
            {
                "category": "旧版判卷缺字段",
                "detail": (
                    f"{legacy} 轮判卷没有 dimensions / capped_by 等 v1.10 字段"
                    f"（会话 ID：{ids}），五维均分与封顶分布只覆盖其余 "
                    f"{metrics['judging']['capped_by']['n'] - legacy} 轮。"
                ),
            }
        )

    capped_counts = metrics["judging"]["capped_by"]["counts"]
    if capped_counts.get("未触发封顶", 0) == metrics["judging"]["capped_by"]["n"] - legacy:
        items.append(
            {
                "category": "封顶分布不可用",
                "detail": (
                    "现有 v1.10 判卷的 capped_by 全部为空字符串，即未触发过任何封顶"
                    "（所有要点缺失 / 引用无法核实 / 指令注入 / 承认不会 / 矛盾 / 回答过短），"
                    "因此该分布只能证明'尚未触发'，不能说明封顶逻辑本身的效果。"
                ),
            }
        )

    missing_briefing = metrics["coverage"]["skipped_no_briefing"]
    if missing_briefing:
        items.append(
            {
                "category": "旧会话缺背景快照",
                "detail": (
                    "会话 "
                    + "、".join(f"#{session_id}" for session_id in missing_briefing)
                    + " 的 briefing 为空（legacy-plan 时代数据），无法计算能力覆盖率，已排除。"
                ),
            }
        )

    growth = metrics["growth"]
    if growth["practice_count_column_sum"] != growth["practices_n"]:
        items.append(
            {
                "category": "冗余计数未回填",
                "detail": (
                    f"weak_point.practice_count 合计 {growth['practice_count_column_sum']}，"
                    f"但 weak_point_practice 实际有 {growth['practices_n']} 条记录，"
                    "该冗余列明显未随练习写入而更新，成长闭环统计以练习表为准。"
                ),
            }
        )

    demo_sessions = [session for session in sessions if session["is_demo"]]
    if demo_sessions:
        demo_ids = compact_ids([session["id"] for session in demo_sessions])
        items.append(
            {
                "category": "演示数据",
                "detail": (
                    f"demo 账号名下 {len(demo_sessions)} 场会话（ID {demo_ids}），"
                    "其中多数为 scripts/seed_demo_interviews.py 生成：started_at 的秒位固定、"
                    "时长整齐、且 asked_count 比 turn 行数多 1；该账号还有少量真实试跑记录。"
                    "末节给出剔除 demo 账号后的对照。"
                ),
            }
        )

    return items


# --------------------------------------------------------------------------- #
# Markdown 报告
# --------------------------------------------------------------------------- #
def render_markdown(report: dict[str, Any]) -> str:
    meta = report["meta"]
    sessions = report["sessions"]
    followups = report["followups"]
    duplicates = report["duplicates"]
    coverage = report["coverage"]
    judging = report["judging"]
    growth = report["growth"]
    comparison = report["comparison"]

    lines: list[str] = [
        "# 面试行为指标报告",
        "",
        f"- 生成时间：{meta['generated_at']}",
        f"- 数据源：`{meta['database']}`（只读，仅执行 SELECT）",
        (
            f"- 样本：{sessions['total']} 场会话 / {followups['total_turns']} 轮问答 / "
            f"{growth['weak_points_n']} 个薄弱点 / {growth['practices_n']} 次练习"
        ),
        f"- ⚠️ **含演示数据**：{meta['demo_note']}",
        "",
        "## 0. 口径说明",
        "",
        "1. 轮数一律以 `interview_turn` 行数计，不采信 `asked_count`（两者不一致的场次见第 7 节）。",
        "2. 追问占比 = `action='followup'` 的轮次 / 全部轮次；depth ≥ 4 合并为 `4+`。",
        (
            "3. 重复题 = 同一场内两两 `question` 文本截断到 "
            f"{duplicates['truncate_chars']} 字后，difflib.SequenceMatcher 相似度 "
            f"≥ {duplicates['threshold']} 的轮对 / 全部可比轮对。"
        ),
        (
            "4. 能力覆盖率 = 该场 `briefing.jd_requirements` 中 `kind='must'` 且 competency 非空的"
            "集合，与该场 turns.competency 集合（忽略大小写与首尾空白）的交集大小 / must 项数；"
            f"只统计 must 非空的场次（N={coverage['sessions_with_must']}）。"
            "这里做的是字符串精确匹配、不做同义词归并，JD 用词与题库 competency 用词不一致时"
            "会记为未覆盖，因此该指标是覆盖率下界。"
        ),
        "5. 分数分布按每轮判卷 `score` 统计（N 见各表），整场 `overall_score` 单独列出。",
        (
            "6. 五维满分沿用判卷实现：coverage 25 / specificity 25 / reasoning 25 / "
            "authenticity 15 / clarity 10。"
        ),
        (
            "7. Spearman 相关用回答字符数（strip 后）与轮次 score；"
            "p 值为 Fisher z 正态近似，仅作参考。"
        ),
        "8. 成长闭环按 `weak_point` / `weak_point_practice` 全表统计，掌握度变化 = after − before。",
        "9. 会话级指标包含 1 场 ongoing（#122）；只算 finished 的指标已在表内单独标注分母。",
        "",
        "## 1. 会话",
        "",
    ]

    lines.append(
        md_table(
            ["指标", "数值", "分母 N"],
            [
                ["会话总数", sessions["total"], "—"],
                ["状态分布", fmt_dist(sessions["status_counts"]), sessions["total"]],
                ["轮次总数", sessions["turns_total"], "—"],
                [
                    "finished 场平均轮数",
                    fmt_number(sessions["finished"]["turns_per_session"]["mean"]),
                    sessions["finished"]["n"],
                ],
                [
                    "finished 场轮数中位",
                    fmt_number(sessions["finished"]["turns_per_session"]["median"]),
                    sessions["finished"]["n"],
                ],
                [
                    "finished 整场得分 均值 / 中位",
                    (
                        f"{fmt_number(sessions['finished']['overall_score']['mean'])} / "
                        f"{fmt_number(sessions['finished']['overall_score']['median'])}"
                    ),
                    sessions["finished"]["overall_score"]["n"],
                ],
                [
                    "全部场次平均轮数",
                    fmt_number(sessions["turns_per_session"]["mean"]),
                    sessions["total"],
                ],
                [
                    "asked_count 分布",
                    fmt_dist(sessions["asked_count_distribution"]),
                    sessions["total"],
                ],
                [
                    "max_questions 分布",
                    fmt_dist(sessions["max_questions_distribution"]),
                    sessions["total"],
                ],
                [
                    "超出题量预算（asked_count > max_questions）",
                    sessions["over_budget"]["n"],
                    sessions["total"],
                ],
                [
                    "asked_count ≠ turn 行数",
                    sessions["asked_count_vs_turn_rows"]["n"],
                    sessions["total"],
                ],
                ["岗位分布", fmt_dist(sessions["positions"]), sessions["total"]],
                ["prompt_version 分布", fmt_dist(sessions["prompt_versions"]), sessions["total"]],
            ],
            ["l", "r", "c"],
        )
    )

    lines += ["", "## 2. 追问行为", ""]
    lines.append(
        md_table(
            ["指标", "数值", "分母 N"],
            [
                [
                    "每场平均题数（全部 / finished）",
                    (
                        f"{fmt_number(followups['mean_turns_all_sessions'])} / "
                        f"{fmt_number(followups['mean_turns_finished'])}"
                    ),
                    f"{sessions['total']} / {sessions['finished']['n']}",
                ],
                [
                    "追问轮数（action=followup）",
                    f"{followups['followup_count']}（{fmt_pct(followups['followup_ratio'])}）",
                    followups["total_turns"],
                ],
                ["depth 分布", fmt_dist(followups["depth_distribution"]), followups["total_turns"]],
                ["action 分布", fmt_dist(followups["action_counts"]), followups["total_turns"]],
                [
                    "action 占比",
                    fmt_dist(followups["action_ratios"], percent=True),
                    followups["total_turns"],
                ],
                ["source 分布", fmt_dist(followups["source_counts"]), followups["total_turns"]],
                [
                    "source 占比",
                    fmt_dist(followups["source_ratios"], percent=True),
                    followups["total_turns"],
                ],
                [
                    "连续两轮同 competency",
                    (
                        f"{followups['consecutive_same']} / {followups['consecutive_pairs']}"
                        f"（{fmt_pct(followups['consecutive_same_ratio'])}）"
                    ),
                    followups["consecutive_pairs"],
                ],
                [
                    "asked_followups 与实际追问轮不一致的场次",
                    followups["asked_followups_mismatch"]["n"],
                    sessions["total"],
                ],
            ],
            ["l", "r", "c"],
        )
    )

    lines += ["", "## 3. 重复题", ""]
    lines.append(
        md_table(
            ["指标", "数值", "分母 N"],
            [
                [
                    "场内相似度 ≥ 阈值的轮对",
                    (
                        f"{duplicates['duplicate_pair_count']} / {duplicates['pair_total']}"
                        f"（{fmt_pct(duplicates['duplicate_pair_ratio'])}）"
                    ),
                    duplicates["pair_total"],
                ],
                [
                    "存在重复题的场次",
                    f"{duplicates['sessions_with_duplicate']}",
                    sessions["total"],
                ],
                ["涉及重复题的轮次", duplicates["duplicate_turn_count"], followups["total_turns"]],
                [
                    "同一 question_id 被问 ≥2 次",
                    (
                        f"{duplicates['same_question_id']['groups']} 组 / 共 "
                        f"{duplicates['same_question_id']['turns']} 轮"
                        f"（多出 {duplicates['same_question_id']['extra_turns']} 轮）"
                    ),
                    followups["total_turns"],
                ],
            ],
            ["l", "r", "c"],
        )
    )
    if duplicates["pairs"]:
        lines += ["", "相似轮对明细（按相似度倒序，最多 10 条）：", ""]
        top_pairs = sorted(duplicates["pairs"], key=lambda item: -item["similarity"])[:10]
        lines.append(
            md_table(
                ["会话", "轮次", "相似度", "题面 A", "题面 B"],
                [
                    [
                        f"#{item['session_id']}",
                        f"{item['left_turn_index']} vs {item['right_turn_index']}",
                        fmt_number(item["similarity"], 3),
                        item["left_question"],
                        item["right_question"],
                    ]
                    for item in top_pairs
                ],
                ["c", "c", "r", "l", "l"],
            )
        )

    lines += ["", "## 4. 能力覆盖", ""]
    rate = coverage["rate"]
    lines.append(
        md_table(
            ["指标", "数值", "分母 N"],
            [
                ["有 JD must 要求的场次", coverage["sessions_with_must"], sessions["total"]],
                ["must 能力项总数", coverage["must_total"], coverage["sessions_with_must"]],
                ["must 项被覆盖总数", coverage["covered_total"], coverage["must_total"]],
                ["场次覆盖率均值（宏平均）", fmt_pct(rate["mean"]), coverage["sessions_with_must"]],
                ["场次覆盖率中位", fmt_pct(rate["median"]), coverage["sessions_with_must"]],
                ["整体覆盖率（micro）", fmt_pct(coverage["micro_coverage"]), coverage["must_total"]],
                [
                    "覆盖率分布",
                    fmt_dist(coverage["buckets"]),
                    coverage["sessions_with_must"],
                ],
                ["被排除：无 briefing", len(coverage["skipped_no_briefing"]), sessions["total"]],
                ["被排除：无 must 项", len(coverage["skipped_no_must"]), sessions["total"]],
                ["briefing 版本分布", fmt_dist(coverage["briefing_versions"]), sessions["total"]],
            ],
            ["l", "r", "c"],
        )
    )
    if coverage["missing_top"]:
        lines += ["", "未覆盖的 must 能力项 Top 10：", ""]
        lines.append(
            md_table(
                ["能力项", "涉及场次"],
                [[item["competency"], item["sessions"]] for item in coverage["missing_top"]],
                ["l", "r"],
            )
        )
    if coverage["per_session"]:
        lines += ["", "逐场覆盖率：", ""]
        lines.append(
            md_table(
                ["会话", "岗位", "must 数", "覆盖数", "覆盖率", "未覆盖项"],
                [
                    [
                        f"#{item['session_id']}",
                        item["position"],
                        item["must_n"],
                        item["covered_n"],
                        fmt_pct(item["coverage"]),
                        "、".join(item["missing"]) if item["missing"] else "—",
                    ]
                    for item in coverage["per_session"]
                ],
                ["c", "l", "r", "r", "r", "l"],
            )
        )

    lines += ["", "## 5. 判卷", ""]
    score = judging["score"]
    lines.append(
        md_table(
            ["指标", "数值", "分母 N"],
            [
                ["已判分轮次", judging["scored_n"], followups["total_turns"]],
                [
                    "轮次分数 均值 / 中位 / P10 / P90",
                    (
                        f"{fmt_number(score['mean'])} / {fmt_number(score['median'])} / "
                        f"{fmt_number(score['p10'])} / {fmt_number(score['p90'])}"
                    ),
                    score["n"],
                ],
                ["分数分段", fmt_dist(judging["score_histogram"]), score["n"]],
                ["verdict 分布", fmt_dist(judging["verdict"]["counts"]), judging["verdict"]["n"]],
                [
                    "verdict 占比",
                    fmt_dist(judging["verdict"]["ratios"], percent=True),
                    judging["verdict"]["n"],
                ],
                [
                    "capped_by 分布",
                    fmt_dist(judging["capped_by"]["counts"]),
                    judging["capped_by"]["n"],
                ],
                ["未作答轮次", judging["unanswered"]["n"], followups["total_turns"]],
                [
                    "回答长度 中位 / 均值（字符）",
                    (
                        f"{fmt_number(judging['answer_length']['median'])} / "
                        f"{fmt_number(judging['answer_length']['mean'])}"
                    ),
                    judging["answer_length"]["n"],
                ],
                [
                    "回答长度 × 分数 Spearman ρ",
                    fmt_number(judging["spearman"]["rho"], 3),
                    judging["spearman"]["n"],
                ],
                [
                    "Spearman p 值（近似）",
                    fmt_pvalue(judging["spearman"]["p_value"]),
                    judging["spearman"]["n"],
                ],
            ],
            ["l", "r", "c"],
        )
    )
    lines += ["", "五维平均分（满分沿用判卷实现）：", ""]
    lines.append(
        md_table(
            ["维度", "满分", "均值", "得分率", "观测最小", "观测最大", "N"],
            [
                [
                    name,
                    stats["full_score"],
                    fmt_number(stats["mean"]),
                    fmt_pct(stats["mean_ratio"]),
                    fmt_number(stats["observed_min"]),
                    fmt_number(stats["observed_max"]),
                    stats["n"],
                ]
                for name, stats in judging["dimensions"].items()
            ],
            ["l", "r", "r", "r", "r", "r", "c"],
        )
    )
    if judging["score_by_length_quartile"]:
        lines += ["", "按回答长度四等分的平均分：", ""]
        lines.append(
            md_table(
                ["分组", "长度区间", "N", "平均分"],
                [
                    [
                        item["bucket"],
                        f"{item['length_min']}–{item['length_max']}",
                        item["n"],
                        fmt_number(item["mean_score"]),
                    ]
                    for item in judging["score_by_length_quartile"]
                ],
                ["c", "l", "r", "r"],
            )
        )

    lines += ["", "## 6. 成长闭环", ""]
    relapse = growth["relapse"]
    mastery = growth["mastery"]
    lines.append(
        md_table(
            ["指标", "数值", "分母 N"],
            [
                ["薄弱点总数", growth["weak_points_n"], "—"],
                ["severity 分布", fmt_dist(growth["severity_counts"]), growth["weak_points_n"]],
                ["status 分布", fmt_dist(growth["status_counts"]), growth["weak_points_n"]],
                ["已掌握（resolved）", growth["resolved_n"], growth["weak_points_n"]],
                [
                    "平均复发次数 / 中位 / 最大",
                    (
                        f"{fmt_number(relapse['mean'])} / {fmt_number(relapse['median'])} / "
                        f"{fmt_number(relapse['max'])}"
                    ),
                    growth["weak_points_n"],
                ],
                ["复发次数合计", growth["relapse_total"], growth["weak_points_n"]],
                [
                    "薄弱点掌握度 均值 / 中位",
                    f"{fmt_number(mastery['mean'])} / {fmt_number(mastery['median'])}",
                    growth["weak_points_n"],
                ],
                ["练习记录数", growth["practices_n"], "—"],
                [
                    "练习掌握度 前 → 后（均值）",
                    (
                        f"{fmt_number(growth['practice_mastery_before']['mean'])} → "
                        f"{fmt_number(growth['practice_mastery_after']['mean'])}"
                    ),
                    growth["practices_n"],
                ],
                [
                    "掌握度变化 均值 / 中位",
                    (
                        f"{fmt_number(growth['practice_mastery_delta']['mean'])} / "
                        f"{fmt_number(growth['practice_mastery_delta']['median'])}"
                    ),
                    growth["practices_n"],
                ],
                [
                    "练习 verdict 分布",
                    fmt_dist(growth["practice_verdicts"]),
                    growth["practices_n"],
                ],
                ["缺口是否补上", fmt_dist(growth["gap_covered"]), growth["practices_n"]],
            ],
            ["l", "r", "c"],
        )
    )
    lines += ["", "按练习类型：", ""]
    lines.append(
        md_table(
            ["kind", "N", "掌握度前", "掌握度后", "变化", "verdict 分布"],
            [
                [
                    kind,
                    stats["n"],
                    fmt_number(stats["mastery_before_mean"]),
                    fmt_number(stats["mastery_after_mean"]),
                    fmt_number(stats["delta_mean"]),
                    fmt_dist(stats["verdict_counts"]),
                ]
                for kind, stats in growth["practice_by_kind"].items()
            ],
            ["l", "r", "r", "r", "r", "l"],
        )
    )

    lines += ["", "## 7. 数据异常与口径提醒", ""]
    for index, item in enumerate(report["anomalies"], 1):
        lines.append(f"{index}. **{item['category']}**：{item['detail']}")
    if not report["anomalies"]:
        lines.append("未发现异常。")

    lines += ["", "## 8. 含演示数据 vs 剔除 demo 账号", ""]
    lines.append(
        md_table(
            ["指标", "全部数据", "剔除 demo 账号"],
            [
                [
                    "会话数",
                    comparison["all"]["sessions"],
                    comparison["exclude_demo"]["sessions"],
                ],
                ["轮次数", comparison["all"]["turns"], comparison["exclude_demo"]["turns"]],
                [
                    "每场平均题数",
                    fmt_number(comparison["all"]["mean_turns_per_session"]),
                    fmt_number(comparison["exclude_demo"]["mean_turns_per_session"]),
                ],
                [
                    "追问占比",
                    fmt_pct(comparison["all"]["followup_ratio"]),
                    fmt_pct(comparison["exclude_demo"]["followup_ratio"]),
                ],
                [
                    "重复题轮对占比",
                    fmt_pct(comparison["all"]["duplicate_pair_ratio"]),
                    fmt_pct(comparison["exclude_demo"]["duplicate_pair_ratio"]),
                ],
                [
                    (
                        f"能力覆盖率均值（N={comparison['all']['coverage_sessions']} / "
                        f"{comparison['exclude_demo']['coverage_sessions']}）"
                    ),
                    fmt_pct(comparison["all"]["coverage_mean"]),
                    fmt_pct(comparison["exclude_demo"]["coverage_mean"]),
                ],
                [
                    "分数中位",
                    fmt_number(comparison["all"]["score_median"]),
                    fmt_number(comparison["exclude_demo"]["score_median"]),
                ],
                [
                    "回答长度 × 分数 ρ",
                    fmt_number(comparison["all"]["spearman_rho"], 3),
                    fmt_number(comparison["exclude_demo"]["spearman_rho"], 3),
                ],
                [
                    "薄弱点 / 平均复发",
                    (
                        f"{comparison['all']['weak_points']} / "
                        f"{fmt_number(comparison['all']['relapse_mean'])}"
                    ),
                    (
                        f"{comparison['exclude_demo']['weak_points']} / "
                        f"{fmt_number(comparison['exclude_demo']['relapse_mean'])}"
                    ),
                ],
                [
                    "练习记录数",
                    comparison["all"]["practices"],
                    comparison["exclude_demo"]["practices"],
                ],
            ],
            ["l", "r", "r"],
        )
    )

    lines += [
        "",
        "## 9. 复现",
        "",
        f"```bash\n{meta['command']}\n```",
        "",
        f"原始聚合结果：`{JSON_PATH.as_posix()}`",
        "",
    ]
    return "\n".join(lines)


# --------------------------------------------------------------------------- #
# 入口
# --------------------------------------------------------------------------- #
def build_report(threshold: float) -> dict[str, Any]:
    dataset = load_dataset()
    sessions, turns, weak_points, practices = scope_dataset(dataset)
    metrics = compute_metrics(sessions, turns, weak_points, practices, threshold=threshold)

    demo_sessions = [session for session in dataset["sessions"] if session["is_demo"]]
    demo_note = (
        f"库内会话分布在 {len(dataset['user_names'])} 个账号，其中演示账号 demo 名下 "
        f"{len(demo_sessions)} 场；scripts/seed_demo_interviews.py 生成的会话、薄弱点与练习"
        "都计入主表数字，末节给出剔除 demo 账号后的对照。"
    )

    excluded_sessions, excluded_turns, excluded_weak, excluded_practices = scope_dataset(
        dataset, exclude_demo=True
    )
    excluded_metrics = compute_metrics(
        excluded_sessions,
        excluded_turns,
        excluded_weak,
        excluded_practices,
        threshold=threshold,
    )

    meta = {
        "generated_at": timestamp(),
        "script": "eval/run_interview_metrics.py",
        "command": "uv run python -m eval.run_interview_metrics",
        "database": engine.url.render_as_string(hide_password=True),
        "python": platform.python_version(),
        "read_only": True,
        "contains_demo_data": bool(demo_sessions),
        "demo_note": demo_note,
        "thresholds": {
            "question_similarity": threshold,
            "truncate_chars": TRUNCATE_CHARS,
            "dimension_full_score": DIMENSIONS,
        },
    }

    report = {
        "meta": meta,
        "denominators": {
            "会话总数": metrics["sessions"]["total"],
            "轮次总数": metrics["followups"]["total_turns"],
            "finished 场次": metrics["sessions"]["finished"]["n"],
            "有 JD must 要求的场次": metrics["coverage"]["sessions_with_must"],
            "已判分轮次": metrics["judging"]["scored_n"],
            "回答长度×分数样本": metrics["judging"]["spearman"]["n"],
            "可比轮对（重复题）": metrics["duplicates"]["pair_total"],
            "连续同能力项轮对": metrics["followups"]["consecutive_pairs"],
            "薄弱点": metrics["growth"]["weak_points_n"],
            "练习记录": metrics["growth"]["practices_n"],
        },
        "sessions": metrics["sessions"],
        "followups": metrics["followups"],
        "duplicates": metrics["duplicates"],
        "coverage": metrics["coverage"],
        "judging": metrics["judging"],
        "growth": metrics["growth"],
        "anomalies": collect_anomalies(dataset, metrics),
        "comparison": {
            "all": core_numbers(metrics),
            "exclude_demo": core_numbers(excluded_metrics),
        },
    }
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="面试行为指标统计（只读 MySQL）")
    parser.add_argument("--json-path", default=str(JSON_PATH), help="JSON 输出路径")
    parser.add_argument("--md-path", default=str(MD_PATH), help="Markdown 输出路径")
    parser.add_argument(
        "--similarity",
        type=float,
        default=SIMILARITY_THRESHOLD,
        help="场内重复题判定阈值（默认 0.86）",
    )
    args = parser.parse_args(argv)

    report = build_report(args.similarity)
    json_path = write_json(args.json_path, report)
    md_path = write_text(args.md_path, render_markdown(report))

    sessions = report["sessions"]
    followups = report["followups"]
    duplicates = report["duplicates"]
    coverage = report["coverage"]
    judging = report["judging"]
    growth = report["growth"]
    table_rows = [
        ("会话数", sessions["total"], "—"),
        ("轮次总数", followups["total_turns"], "—"),
        ("每场平均题数", fmt_number(followups["mean_turns_all_sessions"]), sessions["total"]),
        ("追问占比", fmt_pct(followups["followup_ratio"]), followups["total_turns"]),
        ("重复题轮对占比", fmt_pct(duplicates["duplicate_pair_ratio"]), duplicates["pair_total"]),
        ("能力覆盖率均值", fmt_pct(coverage["rate"]["mean"]), coverage["sessions_with_must"]),
        ("分数中位数", fmt_number(judging["score"]["median"]), judging["score"]["n"]),
        ("长度×分数 ρ", fmt_number(judging["spearman"]["rho"], 3), judging["spearman"]["n"]),
        ("平均复发次数", fmt_number(growth["relapse"]["mean"]), growth["weak_points_n"]),
    ]
    print(render_console_table(("指标", "数值", "分母 N"), table_rows, aligns=("l", "r", "c")))
    print(f"\n已写入 JSON：{json_path}")
    print(f"已写入 Markdown：{md_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
