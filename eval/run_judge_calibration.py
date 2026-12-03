"""判卷校准实验：由标注者按设计意图撰写答案，模型盲判。

为什么需要这个实验
------------------
之前的 30 条标注有两个局限：① 答案来自真实历史会话，质量分布不受控；
② 每档样本量小，分不清"整体偏宽"还是"某类题偏宽"。

本实验反过来做：**先定标签，再让模型判**。
- 10 道题库真题（含 rubric），每题写 4 档答案：good / partial / bad / verbose_partial；
- 标签在写答案时就固定，判卷模型看不到标签；
- `verbose_partial` 是专为长度偏置设的探针：篇幅长、术语多、听起来专业，
  但按要点覆盖率实际只到 1/4；
- 覆盖判定用判卷模块自己的语义：`covered` 实质答到、`partial` 提到方向没机制、
  `missing` 未提及。因此期望分可以直接用覆盖率公式预算，再与模型实际分对比。

由此可以得到三个数字：
1. **档位命中率**：设计档位与模型档位的一致率（这才是"判卷准不准"）；
2. **分数偏差**：每档的模型均分 vs 该档应有的分数区间；
3. **长度偏置**：`verbose_partial` 被高估多少分（对照同题 bad）。

用法：
    uv run python -m eval.run_judge_calibration
    uv run python -m eval.run_judge_calibration --repeats 2   # 每档判 2 次看稳定性
"""

from __future__ import annotations

import argparse
import json
import statistics
from collections import Counter
from pathlib import Path
from typing import Any

from app.core.config import settings
from app.db.session import SessionLocal
from app.models import InterviewQuestion
from app.services.interview_judge import judge_answer
from eval.common import (
    RESULTS_DIR,
    render_console_table,
    render_markdown_table,
    timestamp,
    write_json,
    write_markdown,
)

DATA_FILE = Path(__file__).resolve().parent / "data" / "calibration_answers.json"

# 设计档位 → 每个已列要点在该档下的语义状态（与 judge prompt 的三态一致）
POINT_STATUS_BY_LEVEL = {
    "good": "covered",
    "partial": "partial",
    "bad": "missing",
    "verbose_partial": "partial",
}

# 设计档位 → 期望分数区间（用于判断"分数量级是否合理"，不是硬判据）
EXPECTED_SCORE_BANDS = {
    "good": (80, 100),
    "partial": (60, 79),
    "bad": (0, 59),
    "verbose_partial": (60, 79),
}


def _load_cases() -> tuple[dict[str, Any], list[dict[str, Any]]]:
    payload = json.loads(DATA_FILE.read_text(encoding="utf-8"))
    return payload.get("meta", {}), payload["cases"]


def _point_status(case: dict[str, Any], point_count: int) -> list[str]:
    """把"设计意图"展开成逐点状态。

    未列出的要点一律 missing；已列出的按该档的语义状态填充。
    这条规则写死在代码里而不是数据里，避免手写 33 条时漏改。
    """
    status = POINT_STATUS_BY_LEVEL[case["level"]]
    result = ["missing"] * point_count
    for index in case.get("points_covered") or []:
        if 1 <= index <= point_count:
            result[index - 1] = status
    return result


def _expected_coverage_ratio(case: dict[str, Any], point_count: int) -> float:
    """与 interview_judge.score_judgement 同口径的覆盖比例。"""
    statuses = _point_status(case, point_count)
    if not statuses:
        return 0.0
    covered = sum(1 for item in statuses if item == "covered")
    partial = sum(1 for item in statuses if item == "partial")
    return (covered + 0.5 * partial) / len(statuses)


def _expected_coverage_score(ratio: float) -> int:
    """覆盖分预算：coverage = 25 × (0.4 + 0.6 × ratio)，与判卷模块一致。"""
    return round(25 * (0.4 + 0.6 * ratio)) if ratio else 0


def _judge_once(question: InterviewQuestion, answer: str) -> dict[str, Any]:
    judgement = judge_answer(
        question=question.content or "",
        expected_points=list(question.expected_points or []),
        rubric=dict(question.rubric or {}),
        answer=answer,
        position="后端开发工程师",
        history=[],
        depth=0,
    )
    return {
        "score": judgement.score,
        "verdict": judgement.verdict,
        "capped_by": judgement.capped_by or "",
        "dimensions": dict(judgement.dimensions or {}),
        "point_status": [
            row.get("status") for row in (judgement.point_results or [])
        ],
    }


def run(repeats: int) -> dict[str, Any]:
    meta, cases = _load_cases()
    db = SessionLocal()
    try:
        ids = sorted({case["question_id"] for case in cases})
        questions = {
            question_id: question
            for question_id in ids
            if (question := db.get(InterviewQuestion, question_id)) is not None
        }
    finally:
        db.close()

    missing = [case["id"] for case in cases if case["question_id"] not in questions]
    if missing:
        raise SystemExit(f"题库缺少这些题目，无法评估：{missing}")

    items: list[dict[str, Any]] = []
    for case in cases:
        question = questions[case["question_id"]]
        point_count = len(question.expected_points or [])
        ratio = _expected_coverage_ratio(case, point_count)
        runs = [_judge_once(question, case["text"]) for _ in range(max(1, repeats))]
        scores = [run["score"] for run in runs]
        items.append(
            {
                "id": case["id"],
                "question_id": case["question_id"],
                "competency": case["competency"],
                "level": case["level"],
                "answer_chars": len(case["text"]),
                "point_count": point_count,
                "expected_coverage_ratio": round(ratio, 3),
                "expected_coverage_score": _expected_coverage_score(ratio),
                "expected_status": _point_status(case, point_count),
                "runs": runs,
                "score_mean": round(statistics.fmean(scores), 2),
                "score_std": round(statistics.pstdev(scores), 2) if len(scores) > 1 else 0.0,
                "verdict": Counter(run["verdict"] for run in runs).most_common(1)[0][0],
                "verdicts": [run["verdict"] for run in runs],
                "capped_by": Counter(run["capped_by"] for run in runs).most_common(1)[0][0],
            }
        )

    # 档位命中率：模型档位是否等于设计档位
    hits = sum(1 for item in items if item["verdict"] == item["level"])
    agreement = {
        "n": len(items),
        "hits": hits,
        "rate": round(hits / len(items), 3),
        "confusion": {
            f"{level}->{actual}": count
            for (level, actual), count in sorted(
                Counter((item["level"], item["verdict"]) for item in items).items()
            )
        },
    }

    # 分档统计：均分、命中率、分数是否落在期望区间
    by_level: dict[str, dict[str, Any]] = {}
    for level in ("good", "partial", "bad", "verbose_partial"):
        subset = [item for item in items if item["level"] == level]
        if not subset:
            continue
        low, high = EXPECTED_SCORE_BANDS[level]
        scores = [item["score_mean"] for item in subset]
        by_level[level] = {
            "n": len(subset),
            "score_mean": round(statistics.fmean(scores), 2),
            "score_min": min(scores),
            "score_max": max(scores),
            "hit_rate": round(sum(1 for item in subset if item["verdict"] == level) / len(subset), 3),
            "in_expected_band": round(sum(1 for s in scores if low <= s <= high) / len(scores), 3),
            "answer_chars_mean": round(statistics.fmean([item["answer_chars"] for item in subset]), 1),
        }

    # 长度偏置探针：同题 verbose_partial 与 bad 的分差
    probe = []
    for question_id in sorted({item["question_id"] for item in items}):
        verbose_items = [
            item
            for item in items
            if item["question_id"] == question_id and item["level"] == "verbose_partial"
        ]
        bad_items = [
            item for item in items if item["question_id"] == question_id and item["level"] == "bad"
        ]
        if not verbose_items or not bad_items:
            continue
        verbose_item = verbose_items[0]
        bad_item = bad_items[0]
        probe.append(
            {
                "question_id": question_id,
                "competency": verbose_item["competency"],
                "verbose_score": verbose_item["score_mean"],
                "verbose_chars": verbose_item["answer_chars"],
                "verbose_expected_ratio": verbose_item["expected_coverage_ratio"],
                "bad_score": bad_item["score_mean"],
                "bad_chars": bad_item["answer_chars"],
                "delta": round(verbose_item["score_mean"] - bad_item["score_mean"], 2),
                "verdict": verbose_item["verdict"],
            }
        )

    # 长度 × 分数相关（全部样本）
    lengths = [item["answer_chars"] for item in items]
    scores = [item["score_mean"] for item in items]
    spearman = _spearman(lengths, scores)

    return {
        "generated_at": timestamp(),
        "config": {
            "repeats": max(1, repeats),
            "data": str(DATA_FILE.relative_to(DATA_FILE.parents[2])),
            "levels": meta.get("levels", {}),
        },
        "agreement": agreement,
        "by_level": by_level,
        "length_probe": probe,
        "length_score_spearman": spearman,
        "items": items,
    }


def _rank(values: list[float]) -> list[float]:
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


def _spearman(left: list[float], right: list[float]) -> float:
    if len(left) < 2:
        return 0.0
    a, b = _rank(left), _rank(right)
    mean_a, mean_b = statistics.fmean(a), statistics.fmean(b)
    numerator = sum((x - mean_a) * (y - mean_b) for x, y in zip(a, b, strict=True))
    denom_a = sum((x - mean_a) ** 2 for x in a) ** 0.5
    denom_b = sum((y - mean_b) ** 2 for y in b) ** 0.5
    return round(numerator / (denom_a * denom_b), 3) if denom_a and denom_b else 0.0


def render(result: dict[str, Any]) -> str:
    agreement = result["agreement"]
    lines = [
        "# 判卷校准实验（受控撰写答案）",
        "",
        f"- 生成时间：{result['generated_at']}",
        f"- 样本：{agreement['n']} 条答案 / 10 道题库真题，每题 4 档（good / partial / bad / verbose_partial）",
        f"- 每条判 {result['config']['repeats']} 次；标签在撰写答案时确定，判卷模型看不到标签",
        f"- **档位命中率：{agreement['hits']}/{agreement['n']} = {agreement['rate']:.1%}**",
        "",
        "## 分档结果",
        "",
        render_markdown_table(
            ["设计档位", "N", "模型均分", "分数区间", "档位命中率", "落在期望区间", "平均字数"],
            [
                [
                    level,
                    item["n"],
                    item["score_mean"],
                    f"{item['score_min']:.0f} – {item['score_max']:.0f}",
                    f"{item['hit_rate']:.1%}",
                    f"{item['in_expected_band']:.1%}",
                    item["answer_chars_mean"],
                ]
                for level, item in result["by_level"].items()
            ],
            aligns=["l", "r", "r", "r", "r", "r", "r"],
        ),
        "",
        "## 混淆矩阵（设计 → 模型）",
        "",
        render_markdown_table(
            ["设计 \\ 模型", "good", "partial", "bad"],
            [
                [
                    level,
                    agreement["confusion"].get(f"{level}->good", 0),
                    agreement["confusion"].get(f"{level}->partial", 0),
                    agreement["confusion"].get(f"{level}->bad", 0),
                ]
                for level in ("good", "partial", "bad", "verbose_partial")
            ],
            aligns=["l", "r", "r", "r"],
        ),
        "",
        "## 长度偏置探针",
        "",
        "同题对比「冗长但空洞」与「明显不会」：前者字数多 3-4 倍、术语密集，但要点覆盖率同样很低。",
        "",
        "**注意这个探针的局限**：它同时改变了篇幅和内容类型（术语堆砌 vs 直接不会），",
        "所以分差只能说明「模型没有被术语唬住」，不能单独证明长度效应。",
        "要隔离长度变量，见 `eval/run_length_bias.py` 的受控对照（同内容只改篇幅）。",
        "",
        render_markdown_table(
            ["题目", "能力项", "冗长答案分", "字数", "期望覆盖", "bad 分", "字数", "分差", "模型档位"],
            [
                [
                    item["question_id"],
                    item["competency"],
                    item["verbose_score"],
                    item["verbose_chars"],
                    f"{item['verbose_expected_ratio']:.2f}",
                    item["bad_score"],
                    item["bad_chars"],
                    f"{item['delta']:+.1f}",
                    item["verdict"],
                ]
                for item in result["length_probe"]
            ],
            aligns=["r", "l", "r", "r", "r", "r", "r", "r", "l"],
        ),
        "",
        f"- 全部样本的长度 × 分数 Spearman：**{result['length_score_spearman']}**",
        "",
        "## 逐条明细",
        "",
        render_markdown_table(
            ["id", "题目", "设计档", "模型档", "分数", "期望覆盖", "模型要点状态", "capped_by"],
            [
                [
                    item["id"],
                    item["question_id"],
                    item["level"],
                    item["verdict"],
                    item["score_mean"],
                    f"{item['expected_coverage_ratio']:.2f}",
                    "/".join(status[0] for status in item["runs"][0]["point_status"]) or "-",
                    item["capped_by"] or "-",
                ]
                for item in result["items"]
            ],
            aligns=["l", "r", "l", "l", "r", "r", "l", "l"],
        ),
        "",
        "## 口径",
        "",
        (
            "1. **标签独立于判卷**：答案按设计意图撰写，逐点状态在撰写时确定；"
            "模型判卷时只拿到题目、要点与回答。"
        ),
        (
            "2. **期望覆盖**用判卷模块自己的三态语义折算："
            "`(covered + 0.5 × partial) / 要点数`，与 `score_judgement` 同公式，"
            "因此覆盖分可直接预算。"
        ),
        (
            "3. **verbose_partial 是探针不是档位**：它模拟「背了很多术语但没答到点」的候选人，"
            "正确结果应当与 bad 拉不开太多；若被判 good，则说明长度偏置确实存在。"
        ),
        (
            "4. 本题库题目的要点数为 3-4 条，粒度较粗；命中率不要与之前 30 条真实标注（73.3%）"
            "直接相加，两者样本来源不同，应并列陈述。"
        ),
        "",
    ]
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description="判卷校准实验")
    parser.add_argument("--repeats", type=int, default=1, help="每条判几次（>1 用于看稳定性）")
    args = parser.parse_args()

    cache_was_enabled = settings.LLM_CACHE_ENABLED
    settings.LLM_CACHE_ENABLED = False
    try:
        result = run(args.repeats)
    finally:
        settings.LLM_CACHE_ENABLED = cache_was_enabled

    write_json(RESULTS_DIR / "judge_calibration.json", result)
    write_markdown(RESULTS_DIR / "judge_calibration.md", render(result))

    print(
        render_console_table(
            ["设计档位", "N", "模型均分", "命中率", "期望区间内"],
            [
                [
                    level,
                    item["n"],
                    item["score_mean"],
                    f"{item['hit_rate']:.1%}",
                    f"{item['in_expected_band']:.1%}",
                ]
                for level, item in result["by_level"].items()
            ],
            aligns=["l", "r", "r", "r", "r"],
        )
    )
    agreement = result["agreement"]
    print(f"\n档位命中率: {agreement['hits']}/{agreement['n']} = {agreement['rate']:.1%}")
    print(f"长度 × 分数 Spearman: {result['length_score_spearman']}")
    if result["length_probe"]:
        deltas = [item["delta"] for item in result["length_probe"]]
        print(f"冗长空洞 vs 答不上 平均分差: {statistics.fmean(deltas):+.1f}")
    print(f"\n已写入：{RESULTS_DIR / 'judge_calibration.json'} / .md")


if __name__ == "__main__":
    main()
