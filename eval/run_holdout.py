"""held-out 验证集：与 dev 集完全独立，专门检验判卷改动是否真实提升。

为什么需要它
------------
A 集（33 条受控撰写）与 B 集（30 条真实盲标）给出的结论互相矛盾：
A 集里 partial 全掉到 bad，B 集里 partial 有一半被抬到 good。
根因不是 prompt 措辞，而是**两批数据的 partial 处在完全不同的分数区间**：

- A 集 partial 是我刻意写短的（82-189 字），分数 38-61；
- B 集 partial 是真实候选人写的（746-1577 字），分数 65-90。

也就是说，判卷实际上在按「说得详实程度」给分，而不是按「要点命中比例」。
本验证集把这两个变量拆开：**同一道题，长 partial 与短 partial 的要点覆盖完全相同，
只有篇幅差 8-10 倍**。如果新口径正确，两者分数应该接近；
如果旧的"按详实度"倾向还在，长 partial 会显著更高。

用法：
    uv run python -m eval.run_holdout                  # 只看当前口径
    uv run python -m eval.run_holdout --tag before     # 打标签存档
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

DATA_FILE = Path(__file__).resolve().parent / "data" / "holdout_answers.json"

LEVELS = ("good", "partial_short", "partial_long", "bad")
# 期望档位：两种 partial 都应落在 partial
EXPECTED_VERDICT = {
    "good": "good",
    "partial_short": "partial",
    "partial_long": "partial",
    "bad": "bad",
}


def _load() -> dict[str, Any]:
    return json.loads(DATA_FILE.read_text(encoding="utf-8"))


def _judge(question: InterviewQuestion, answer: str) -> dict[str, Any]:
    judgement = judge_answer(
        question=question.content or "",
        expected_points=list(question.expected_points or []),
        rubric=dict(question.rubric or {}),
        answer=answer,
        position="后端开发工程师",
        history=[],
        depth=0,
    )
    results = judgement.point_results or []
    covered = sum(1 for row in results if row.get("status") == "covered")
    partial = sum(1 for row in results if row.get("status") == "partial")
    total = len(results) or 1
    return {
        "score": judgement.score,
        "verdict": judgement.verdict,
        "dimensions": dict(judgement.dimensions or {}),
        "status": [row.get("status") for row in results],
        "coverage_ratio": round((covered + 0.5 * partial) / total, 3),
        "capped_by": judgement.capped_by or "",
    }


def run(repeats: int, tag: str) -> dict[str, Any]:
    payload = _load()
    cases = payload["cases"]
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

    rows: list[dict[str, Any]] = []
    for case in cases:
        question = questions.get(case["question_id"])
        if question is None:
            continue
        runs = [_judge(question, case["text"]) for _ in range(max(1, repeats))]
        scores = [item["score"] for item in runs]
        rows.append(
            {
                "id": case["id"],
                "question_id": case["question_id"],
                "competency": case["competency"],
                "level": case["level"],
                "expected_verdict": EXPECTED_VERDICT[case["level"]],
                "points_covered": case.get("points_covered") or [],
                "point_count": len(question.expected_points or []),
                "chars": len(case["text"]),
                "score_mean": round(statistics.fmean(scores), 2),
                "score_std": round(statistics.pstdev(scores), 2) if len(scores) > 1 else 0.0,
                "verdict": Counter(item["verdict"] for item in runs).most_common(1)[0][0],
                "coverage_ratio": runs[0]["coverage_ratio"],
                "status": runs[0]["status"],
                "capped_by": runs[0]["capped_by"],
            }
        )

    hits = sum(1 for row in rows if row["verdict"] == row["expected_verdict"])
    agreement = {
        "n": len(rows),
        "hits": hits,
        "rate": round(hits / len(rows), 3) if rows else 0.0,
        "confusion": {
            f"{level}->{actual}": count
            for (level, actual), count in sorted(
                Counter(
                    (row["level"], row["verdict"]) for row in rows
                ).items()
            )
        },
    }

    by_level: dict[str, dict[str, Any]] = {}
    for level in LEVELS:
        subset = [row for row in rows if row["level"] == level]
        if not subset:
            continue
        by_level[level] = {
            "n": len(subset),
            "score_mean": round(statistics.fmean([row["score_mean"] for row in subset]), 2),
            "score_min": min(row["score_mean"] for row in subset),
            "score_max": max(row["score_mean"] for row in subset),
            "chars_mean": round(statistics.fmean([row["chars"] for row in subset]), 1),
            "hit_rate": round(
                sum(1 for row in subset if row["verdict"] == row["expected_verdict"]) / len(subset), 3
            ),
        }

    # 核心对照：同题长 partial vs 短 partial（要点覆盖相同，篇幅差 8-10 倍）
    pairs = []
    for question_id in sorted({row["question_id"] for row in rows}):
        short = next(
            (row for row in rows if row["question_id"] == question_id and row["level"] == "partial_short"),
            None,
        )
        long = next(
            (row for row in rows if row["question_id"] == question_id and row["level"] == "partial_long"),
            None,
        )
        if short is None or long is None:
            continue
        pairs.append(
            {
                "question_id": question_id,
                "competency": short["competency"],
                "short_score": short["score_mean"],
                "short_chars": short["chars"],
                "long_score": long["score_mean"],
                "long_chars": long["chars"],
                "delta": round(long["score_mean"] - short["score_mean"], 2),
                "char_ratio": round(long["chars"] / max(1, short["chars"]), 1),
            }
        )

    deltas = [item["delta"] for item in pairs]
    length_effect = {
        "pairs": len(pairs),
        "mean_delta": round(statistics.fmean(deltas), 2) if deltas else 0.0,
        "max_delta": max(deltas) if deltas else 0.0,
        "min_delta": min(deltas) if deltas else 0.0,
        "positive": sum(1 for value in deltas if value > 0),
    }

    return {
        "generated_at": timestamp(),
        "tag": tag,
        "config": {"repeats": max(1, repeats), "data": DATA_FILE.name},
        "agreement": agreement,
        "by_level": by_level,
        "length_effect": length_effect,
        "pairs": pairs,
        "rows": rows,
    }


def render(result: dict[str, Any]) -> str:
    agreement = result["agreement"]
    effect = result["length_effect"]
    lines = [
        f"# held-out 验证（{result['tag']}）",
        "",
        f"- 生成时间：{result['generated_at']}",
        f"- 样本：{agreement['n']} 条 / 7 道未使用过的题库题，每档 7 条（good / partial_short / partial_long / bad）",
        f"- 每条判 {result['config']['repeats']} 次",
        f"- **档位命中率：{agreement['hits']}/{agreement['n']} = {agreement['rate']:.1%}**",
        "",
        "## 分档结果",
        "",
        render_markdown_table(
            ["档位", "N", "均分", "区间", "平均字数", "命中率"],
            [
                [
                    level,
                    item["n"],
                    item["score_mean"],
                    f"{item['score_min']:.0f} – {item['score_max']:.0f}",
                    item["chars_mean"],
                    f"{item['hit_rate']:.1%}",
                ]
                for level, item in result["by_level"].items()
            ],
            aligns=["l", "r", "r", "r", "r", "r"],
        ),
        "",
        "## 核心对照：详实度效应",
        "",
        "同题长短两个 partial，**要点覆盖完全相同**，只有篇幅差数倍。",
        "分差为正说明长答案被系统性抬高（即分数在跟篇幅走，而不是跟要点走）。",
        "",
        render_markdown_table(
            ["题目", "能力项", "短 partial", "字数", "长 partial", "字数", "分差", "字数比"],
            [
                [
                    item["question_id"],
                    item["competency"],
                    item["short_score"],
                    item["short_chars"],
                    item["long_score"],
                    item["long_chars"],
                    f"{item['delta']:+.1f}",
                    f"{item['char_ratio']:.1f}x",
                ]
                for item in result["pairs"]
            ],
            aligns=["r", "l", "r", "r", "r", "r", "r", "r"],
        ),
        "",
        render_markdown_table(
            ["指标", "数值"],
            [
                ["对照组数", effect["pairs"]],
                ["长-短平均分差", f"{effect['mean_delta']:+.2f}"],
                ["分差范围", f"{effect['min_delta']:+.1f} ~ {effect['max_delta']:+.1f}"],
                ["长答案更高的组数", f"{effect['positive']}/{effect['pairs']}"],
            ],
            aligns=["l", "r"],
        ),
        "",
        "## 混淆矩阵",
        "",
        render_markdown_table(
            ["设计 → 模型", "good", "partial", "bad"],
            [
                [
                    level,
                    agreement["confusion"].get(f"{level}->good", 0),
                    agreement["confusion"].get(f"{level}->partial", 0),
                    agreement["confusion"].get(f"{level}->bad", 0),
                ]
                for level in LEVELS
            ],
            aligns=["l", "r", "r", "r"],
        ),
        "",
        "## 逐条明细",
        "",
        render_markdown_table(
            ["id", "题目", "档位", "模型档", "分数", "字数", "覆盖比例", "要点状态", "封顶"],
            [
                [
                    row["id"],
                    row["question_id"],
                    row["level"],
                    row["verdict"],
                    row["score_mean"],
                    row["chars"],
                    f"{row['coverage_ratio']:.2f}",
                    "/".join(str(status)[0] for status in row["status"]) or "-",
                    row["capped_by"] or "-",
                ]
                for row in result["rows"]
            ],
            aligns=["l", "r", "l", "l", "r", "r", "r", "l", "l"],
        ),
        "",
        "## 口径",
        "",
        (
            "1. **本集从未参与调参**：题目与答案都是新建的，与 A 集（33 条）、"
            "B 集（30 条真实盲标）不重叠，因此可以作为改动效果的独立检验。"
        ),
        (
            "2. **长 partial 是刻意设计的探针**：它写了 400-470 字、术语密集、结构完整，"
            "但按 rubric 只覆盖 1 个要点——这正是真实候选人最常见的失败模式。"
        ),
        (
            "3. **核心指标是 `长-短平均分差`**：理想情况下两种 partial 应接近 0 差异，"
            "因为它们对同一份 rubric 的命中数相同。分差越大，说明判卷越依赖篇幅而非内容。"
        ),
        (
            "4. 每档只有 7 条，命中率不要做小数点级比较；方向与配对分差比绝对准确率更可信。"
        ),
        "",
    ]
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description="held-out 验证")
    parser.add_argument("--repeats", type=int, default=2)
    parser.add_argument("--tag", default="current")
    parser.add_argument("--no-write", action="store_true")
    args = parser.parse_args()

    cache_was_enabled = settings.LLM_CACHE_ENABLED
    settings.LLM_CACHE_ENABLED = False
    try:
        result = run(args.repeats, args.tag)
    finally:
        settings.LLM_CACHE_ENABLED = cache_was_enabled

    if not args.no_write:
        write_json(RESULTS_DIR / f"holdout_{args.tag}.json", result)
        write_markdown(RESULTS_DIR / f"holdout_{args.tag}.md", render(result))

    print(
        render_console_table(
            ["档位", "N", "均分", "平均字数", "命中率"],
            [
                [level, item["n"], item["score_mean"], item["chars_mean"], f"{item['hit_rate']:.1%}"]
                for level, item in result["by_level"].items()
            ],
            aligns=["l", "r", "r", "r", "r"],
        )
    )
    agreement = result["agreement"]
    effect = result["length_effect"]
    print(f"\n档位命中率: {agreement['hits']}/{agreement['n']} = {agreement['rate']:.1%}")
    print(f"长-短 partial 平均分差: {effect['mean_delta']:+.2f}  "
          f"（{effect['positive']}/{effect['pairs']} 组长答案更高）")


if __name__ == "__main__":
    main()
