"""判卷稳定性与区分度评估（真实模型，可重复跑）。

回答三个面试官一定会问的问题：
1. **稳定性**：同一道题、同一个回答，重复判 3 次，分数会不会飘？
2. **区分度**：作者自评为"答得水"与"答得扎实"的两组回答，分数能不能分开？
3. **偏置**：分数是否主要由回答长度决定？（长度与分数的秩相关）

注意：
- 必须关闭精确缓存，否则重复判卷会直接命中缓存，测出来的是缓存不是模型；
- 本脚本不绑定 user/session 上下文，调用日志的 user_id/session_id 为空，
  这样不会污染"按场成本"报表，但会进入全局 judge 场景的调用统计；
- 稳定性不等于与人一致：一致率需要人工标注，见 `eval/label_judge.py`。

用法：
    uv run python -m eval.run_judge_stability --repeats 3 --sample 24
"""

from __future__ import annotations

import argparse
import math
import statistics
from collections import Counter
from typing import Any

from sqlalchemy import select

from app.core.config import settings
from app.db.session import SessionLocal
from app.models import InterviewSession, InterviewTurn
from app.services.interview_judge import VERDICT_GOOD, VERDICT_PARTIAL, judge_answer
from eval.common import (
    RESULTS_DIR,
    render_console_table,
    render_markdown_table,
    timestamp,
    write_json,
    write_markdown,
)

# 作者自评锚点（HANDOFF v1.18：会话 21 是"答得很水"的一场，会话 10 细节扎实）
ANCHORS = {10: "strong", 21: "weak"}
ANCHOR_SESSIONS = (10, 21)


def _rank(values: list[float]) -> list[float]:
    """平均秩（处理并列），用于 Spearman / AUC。"""
    order = sorted(range(len(values)), key=lambda index: values[index])
    ranks = [0.0] * len(values)
    position = 0
    while position < len(order):
        end = position
        while end + 1 < len(order) and values[order[end + 1]] == values[order[position]]:
            end += 1
        average = (position + end) / 2 + 1
        for index in range(position, end + 1):
            ranks[order[index]] = average
        position = end + 1
    return ranks


def _pearson(left: list[float], right: list[float]) -> float:
    if len(left) < 2:
        return 0.0
    mean_left = statistics.fmean(left)
    mean_right = statistics.fmean(right)
    numerator = sum((a - mean_left) * (b - mean_right) for a, b in zip(left, right, strict=True))
    denom_left = math.sqrt(sum((a - mean_left) ** 2 for a in left))
    denom_right = math.sqrt(sum((b - mean_right) ** 2 for b in right))
    if denom_left == 0 or denom_right == 0:
        return 0.0
    return numerator / (denom_left * denom_right)


def _spearman(left: list[float], right: list[float]) -> float:
    return _pearson(_rank(left), _rank(right))


def _auc(positive: list[float], negative: list[float]) -> float:
    """Mann-Whitney U 换算法：正样本分数高于负样本的概率。"""
    if not positive or not negative:
        return 0.0
    wins = 0.0
    for pos in positive:
        for neg in negative:
            if pos > neg:
                wins += 1
            elif pos == neg:
                wins += 0.5
    return wins / (len(positive) * len(negative))


def _load_turns(db, sample: int) -> list[tuple[InterviewTurn, InterviewSession]]:
    """锚点会话全取，其余会话按 id/turn_index 稳定补齐。"""
    rows: list[tuple[InterviewTurn, InterviewSession]] = []
    for session_id in ANCHOR_SESSIONS:
        session = db.get(InterviewSession, session_id)
        if session is None:
            continue
        turns = db.scalars(
            select(InterviewTurn)
            .where(InterviewTurn.session_id == session_id, InterviewTurn.answer.is_not(None))
            .order_by(InterviewTurn.turn_index)
        ).all()
        rows.extend((turn, session) for turn in turns if (turn.answer or "").strip())

    if len(rows) < sample:
        extra = db.execute(
            select(InterviewTurn, InterviewSession)
            .join(InterviewSession, InterviewTurn.session_id == InterviewSession.id)
            .where(
                InterviewTurn.answer.is_not(None),
                InterviewTurn.session_id.notin_(ANCHOR_SESSIONS),
                InterviewSession.user_id.in_([1, 5]),
            )
            .order_by(InterviewTurn.session_id, InterviewTurn.turn_index)
        ).all()
        for turn, session in extra:
            if len(rows) >= sample:
                break
            if (turn.answer or "").strip():
                rows.append((turn, session))
    return rows[:sample]


def _judge_once(turn: InterviewTurn, session: InterviewSession, answer: str) -> dict[str, Any]:
    judgement = judge_answer(
        question=turn.question or "",
        expected_points=list(turn.expected_points or []),
        rubric=dict(turn.rubric or {}),
        answer=answer,
        position=session.position,
        history=[],
        depth=turn.depth or 0,
    )
    return {
        "score": judgement.score,
        "verdict": judgement.verdict,
        "dimensions": dict(judgement.dimensions or {}),
        "capped_by": judgement.capped_by or "",
    }


def run(repeats: int, sample: int) -> dict[str, Any]:
    db = SessionLocal()
    try:
        rows = _load_turns(db, sample)
        items: list[dict[str, Any]] = []
        for turn, session in rows:
            answer = (turn.answer or "").strip()
            runs = [_judge_once(turn, session, answer) for _ in range(repeats)]
            scores = [run["score"] for run in runs]
            verdicts = [run["verdict"] for run in runs]
            dimensions: dict[str, list[int]] = {}
            for run in runs:
                for name, value in run["dimensions"].items():
                    dimensions.setdefault(name, []).append(int(value))
            items.append(
                {
                    "session_id": session.id,
                    "turn_index": turn.turn_index,
                    "group": ANCHORS.get(session.id, "unlabeled"),
                    "competency": turn.competency,
                    "question": (turn.question or "")[:120],
                    "answer_chars": len(answer),
                    "stored_score": turn.score,
                    "runs": runs,
                    "score_mean": round(statistics.fmean(scores), 2),
                    "score_std": round(statistics.pstdev(scores), 2) if len(scores) > 1 else 0.0,
                    "score_range": max(scores) - min(scores),
                    "verdict_set": sorted(set(verdicts)),
                    "dimension_std": {
                        name: round(statistics.pstdev(values), 2)
                        for name, values in dimensions.items()
                        if len(values) > 1
                    },
                }
            )
    finally:
        db.close()

    scores = [item["score_mean"] for item in items]
    stds = [item["score_std"] for item in items]
    ranges = [item["score_range"] for item in items]
    flips = [item for item in items if len(item["verdict_set"]) > 1]

    # verdict 翻转是否只是"分数刚好压在阈值上"：把样本按到最近阈值的距离切开
    def threshold_distance(item: dict[str, Any]) -> float:
        return min(
            abs(item["score_mean"] - VERDICT_PARTIAL),
            abs(item["score_mean"] - VERDICT_GOOD),
        )

    near = [item for item in items if threshold_distance(item) <= 5]
    far = [item for item in items if threshold_distance(item) > 5]
    boundary = {
        "thresholds": [VERDICT_PARTIAL, VERDICT_GOOD],
        "near_n": len(near),
        "near_flip_rate": round(
            sum(1 for item in near if len(item["verdict_set"]) > 1) / len(near), 3
        )
        if near
        else 0.0,
        "far_n": len(far),
        "far_flip_rate": round(
            sum(1 for item in far if len(item["verdict_set"]) > 1) / len(far), 3
        )
        if far
        else 0.0,
        "max_flip_distance": round(
            max((threshold_distance(item) for item in flips), default=0.0), 2
        ),
    }

    strong = [item["score_mean"] for item in items if item["group"] == "strong"]
    weak = [item["score_mean"] for item in items if item["group"] == "weak"]

    dimension_names = sorted({name for item in items for name in item["dimension_std"]})
    dimension_stability = {
        name: round(
            statistics.fmean(
                [item["dimension_std"][name] for item in items if name in item["dimension_std"]]
            ),
            2,
        )
        for name in dimension_names
    }

    overall = {
        "items": len(items),
        "repeats": repeats,
        "mean_score_std": round(statistics.fmean(stds), 2) if stds else 0.0,
        "median_score_std": round(statistics.median(stds), 2) if stds else 0.0,
        "max_score_range": max(ranges) if ranges else 0,
        "share_range_le_5": round(sum(1 for value in ranges if value <= 5) / len(items), 3)
        if items
        else 0.0,
        "verdict_flip_rate": round(len(flips) / len(items), 3) if items else 0.0,
        "verdict_boundary": boundary,
        "dimension_mean_std": dimension_stability,
        "score_range_min_max": [
            round(min(scores), 2) if scores else 0,
            round(max(scores), 2) if scores else 0,
        ],
        "score_mean": round(statistics.fmean(scores), 2) if scores else 0.0,
        "anchor_groups": {
            "strong": {
                "n": len(strong),
                "mean": round(statistics.fmean(strong), 2) if strong else 0.0,
                "scores": [round(value, 1) for value in strong],
            },
            "weak": {
                "n": len(weak),
                "mean": round(statistics.fmean(weak), 2) if weak else 0.0,
                "scores": [round(value, 1) for value in weak],
            },
        },
        "auc_strong_vs_weak": round(_auc(strong, weak), 3),
        "length_score_spearman": round(
            _spearman(
                [float(item["answer_chars"]) for item in items],
                [float(item["score_mean"]) for item in items],
            ),
            3,
        ),
        "drift_vs_stored": {
            "n": sum(1 for item in items if item["stored_score"] is not None),
            "mean_abs_diff": round(
                statistics.fmean(
                    [
                        abs(item["score_mean"] - float(item["stored_score"]))
                        for item in items
                        if item["stored_score"] is not None
                    ]
                ),
                2,
            )
            if any(item["stored_score"] is not None for item in items)
            else 0.0,
        },
        "verdict_counter": Counter(
            run["verdict"] for item in items for run in item["runs"]
        ).most_common(),
    }
    return {"generated_at": timestamp(), "config": {"repeats": repeats, "sample": sample}, "overall": overall, "items": items}


def render(result: dict[str, Any]) -> str:
    overall = result["overall"]
    lines = [
        "# 判卷稳定性与区分度",
        "",
        f"- 生成时间：{result['generated_at']}",
        f"- 样本：{overall['items']} 个回答 × 每个重复判 {overall['repeats']} 次（真实模型、关闭缓存）",
        (
            "- 数据来源：会话 10（作者自评扎实）与会话 21（作者自评水）全部有答案轮次，"
            "其余用真实用户会话补齐；不含演示账号"
        ),
        "",
        "## 稳定性",
        "",
        render_markdown_table(
            ["指标", "数值", "含义"],
            [
                ["分数标准差（均值）", overall["mean_score_std"], "同一回答重复判卷的组内波动，越小越稳"],
                ["分数标准差（中位）", overall["median_score_std"], "抗极端值"],
                ["分数极差最大值", overall["max_score_range"], "最不稳定的一条差多少分"],
                ["极差 ≤ 5 分的占比", f"{overall['share_range_le_5']:.1%}", "重复判卷基本不飘的样本比例"],
                ["verdict 翻转率", f"{overall['verdict_flip_rate']:.1%}", "good/partial/bad 在重复判卷中变过档的比例"],
                [
                    "翻转是否只发生在阈值附近",
                    (
                        f"{overall['verdict_boundary']['near_flip_rate']:.1%} vs "
                        f"{overall['verdict_boundary']['far_flip_rate']:.1%}"
                    ),
                    (
                        f"距阈值≤5 分（N={overall['verdict_boundary']['near_n']}） vs "
                        f"距阈值>5 分（N={overall['verdict_boundary']['far_n']}）的翻转率；"
                        f"翻转样本最远距阈值 {overall['verdict_boundary']['max_flip_distance']} 分"
                    ),
                ],
                *[
                    [f"维度波动 {name}", value, "该维度重复判卷的平均标准差"]
                    for name, value in overall["dimension_mean_std"].items()
                ],
            ],
            aligns=["l", "r", "l"],
        ),
        "",
        "## 区分度（作者自评锚点）",
        "",
        render_markdown_table(
            ["组", "N", "均分"],
            [
                ["扎实（会话 10）", overall["anchor_groups"]["strong"]["n"], overall["anchor_groups"]["strong"]["mean"]],
                ["水（会话 21）", overall["anchor_groups"]["weak"]["n"], overall["anchor_groups"]["weak"]["mean"]],
            ],
            aligns=["l", "r", "r"],
        ),
        f"\n- AUC（扎实 vs 水）：**{overall['auc_strong_vs_weak']}**（1.0 = 完全分开，0.5 = 随机）",
        "",
        "## 偏置与漂移",
        "",
        render_markdown_table(
            ["指标", "数值", "说明"],
            [
                ["长度 × 分数 Spearman", overall["length_score_spearman"], "接近 1 说明分数主要在奖励长度"],
                ["与历史分数平均绝对差", overall["drift_vs_stored"]["mean_abs_diff"], f"N={overall['drift_vs_stored']['n']}，反映 prompt/模型变化后的漂移"],
            ],
            aligns=["l", "r", "l"],
        ),
        "",
        "## 口径与局限",
        "",
        "1. **稳定性 ≠ 与人一致**：这里测的是同一模型重复判卷的方差；与人工标注的一致率需要标注集，工具见 `eval/label_judge.py`。",
        "2. **锚点只有两组共 15 条**：AUC 对单条样本敏感，应视为方向性证据，不是统计结论。",
        "3. 判卷温度为 0，但服务端仍可能有非确定性；重复判卷的方差正是要暴露这部分。",
        "4. 关闭了精确缓存，避免把缓存命中误当成「稳定」。",
        "",
        "## 逐条明细",
        "",
        render_markdown_table(
            ["会话", "轮", "组", "能力项", "长度", "均分", "标准差", "极差", "verdict"],
            [
                [
                    item["session_id"],
                    item["turn_index"],
                    item["group"],
                    item["competency"] or "-",
                    item["answer_chars"],
                    item["score_mean"],
                    item["score_std"],
                    item["score_range"],
                    "/".join(item["verdict_set"]),
                ]
                for item in result["items"]
            ],
            aligns=["r", "r", "l", "l", "r", "r", "r", "r", "l"],
        ),
        "",
    ]
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description="判卷稳定性与区分度评估")
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument("--sample", type=int, default=24)
    args = parser.parse_args()

    cache_was_enabled = settings.LLM_CACHE_ENABLED
    settings.LLM_CACHE_ENABLED = False
    try:
        result = run(repeats=max(2, args.repeats), sample=max(2, args.sample))
    finally:
        settings.LLM_CACHE_ENABLED = cache_was_enabled

    write_json(RESULTS_DIR / "judge_stability.json", result)
    write_markdown(RESULTS_DIR / "judge_stability.md", render(result))
    print(
        render_console_table(
            ["指标", "数值"],
            [
                ["样本", result["overall"]["items"]],
                ["重复次数", result["overall"]["repeats"]],
                ["分数标准差(均值)", result["overall"]["mean_score_std"]],
                ["verdict 翻转率", f"{result['overall']['verdict_flip_rate']:.1%}"],
                ["AUC 扎实vs水", result["overall"]["auc_strong_vs_weak"]],
                ["长度×分数 Spearman", result["overall"]["length_score_spearman"]],
            ],
            aligns=["l", "r"],
        )
    )
    print(f"\n已写入：{RESULTS_DIR / 'judge_stability.json'} / .md")


if __name__ == "__main__":
    main()
