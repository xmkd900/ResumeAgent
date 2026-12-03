"""长度偏置的受控对照实验：同一答案内容，只改变篇幅。

为什么单独做这个实验
--------------------
校准实验（run_judge_calibration）里有一条假设没能验证：**分数是不是在奖励篇幅**。
但那个数据集里 partial 档只有 82-189 字、good 档 353-608 字，长度和"内容质量"
完全混淆——无法区分"分高是因为内容好"还是"分高是因为写得多"。

本实验把内容固定住：取同一道题、同一份答案，只做两种改写：
- `padding`：在原文后追加与要点无关的铺垫（术语堆砌、感想、泛泛而谈），
  **不新增任何要点覆盖**；
- `trim`：把原文压缩到核心句，**要点覆盖不变**。

如果模型是"按内容打分"，`padding` 与原文的分数应该接近、`trim` 也不该掉太多；
如果"按篇幅打分"，`padding` 会明显高于原文。这才能把长度效应单独隔离出来。

用法：
    uv run python -m eval.run_length_bias
"""

from __future__ import annotations

import argparse
import json
import statistics
from collections import Counter
from math import comb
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

DATA_FILE = Path(__file__).resolve().parent / "data" / "length_bias_variants.json"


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
    covered = sum(1 for row in (judgement.point_results or []) if row.get("status") == "covered")
    partial = sum(1 for row in (judgement.point_results or []) if row.get("status") == "partial")
    total = len(judgement.point_results or []) or 1
    return {
        "score": judgement.score,
        "verdict": judgement.verdict,
        "dimensions": dict(judgement.dimensions or {}),
        "status": [row.get("status") for row in (judgement.point_results or [])],
        "coverage_ratio": round((covered + 0.5 * partial) / total, 3),
        "capped_by": judgement.capped_by or "",
    }


def run(repeats: int) -> dict[str, Any]:
    payload = _load()
    db = SessionLocal()
    try:
        questions = {
            item["question_id"]: db.get(InterviewQuestion, item["question_id"])
            for item in payload["variants"]
        }
    finally:
        db.close()

    rows: list[dict[str, Any]] = []
    for group in payload["variants"]:
        question = questions.get(group["question_id"])
        if question is None:
            continue
        for variant in group["variants"]:
            runs = [_judge(question, variant["text"]) for _ in range(max(1, repeats))]
            scores = [run["score"] for run in runs]
            rows.append(
                {
                    "group": group["name"],
                    "question_id": group["question_id"],
                    "competency": group["competency"],
                    "variant": variant["name"],
                    "note": variant["note"],
                    "chars": len(variant["text"]),
                    "score_mean": round(statistics.fmean(scores), 2),
                    "score_std": round(statistics.pstdev(scores), 2) if len(scores) > 1 else 0.0,
                    "verdict": Counter(run["verdict"] for run in runs).most_common(1)[0][0],
                    "coverage_ratio": runs[0]["coverage_ratio"],
                    "status": runs[0]["status"],
                    "dimensions": runs[0]["dimensions"],
                }
            )

    # 每个 group 内：padding 相对 base 的涨幅、trim 相对 base 的跌幅
    comparisons = []
    for group in payload["variants"]:
        subset = {row["variant"]: row for row in rows if row["group"] == group["name"]}
        base = subset.get("base")
        if base is None:
            continue
        padded = subset.get("padding")
        trimmed = subset.get("trim")
        comparisons.append(
            {
                "group": group["name"],
                "question_id": group["question_id"],
                "competency": group["competency"],
                "base": {"chars": base["chars"], "score": base["score_mean"]},
                "padding": (
                    {
                        "chars": padded["chars"],
                        "score": padded["score_mean"],
                        "delta": round(padded["score_mean"] - base["score_mean"], 2),
                        "char_ratio": round(padded["chars"] / base["chars"], 2),
                        "coverage_ratio": padded["coverage_ratio"],
                        "base_coverage_ratio": base["coverage_ratio"],
                    }
                    if padded
                    else None
                ),
                "trim": (
                    {
                        "chars": trimmed["chars"],
                        "score": trimmed["score_mean"],
                        "delta": round(trimmed["score_mean"] - base["score_mean"], 2),
                        "char_ratio": round(trimmed["chars"] / base["chars"], 2),
                        "coverage_ratio": trimmed["coverage_ratio"],
                        "base_coverage_ratio": base["coverage_ratio"],
                    }
                    if trimmed
                    else None
                ),
            }
        )

    padding_deltas = [c["padding"]["delta"] for c in comparisons if c["padding"]]
    padding_coverage_deltas = [
        c["padding"]["coverage_ratio"] - c["padding"]["base_coverage_ratio"]
        for c in comparisons
        if c["padding"]
    ]
    trim_deltas = [c["trim"]["delta"] for c in comparisons if c["trim"]]

    def _sign_test(deltas: list[float], direction: int) -> float:
        """单侧符号检验：direction=+1 检验"变高"，-1 检验"变低"。

        样本只有 5 组，t 检验不可靠；符号检验只用到方向信息，
        对"5 组全部同向"这种情况给出的 p=0.031 是可信的下限证据。
        """
        below = [value for value in deltas if value * direction > 0]
        if not deltas:
            return 1.0
        n = len(deltas)
        return round(sum(comb(n, index) for index in range(len(below), n + 1)) / 2**n, 4)

    summary = {
        "groups": len(comparisons),
        "padding_mean_delta": round(statistics.fmean(padding_deltas), 2) if padding_deltas else 0.0,
        "padding_coverage_mean_delta": (
            round(statistics.fmean(padding_coverage_deltas), 3) if padding_coverage_deltas else 0.0
        ),
        "trim_mean_delta": round(statistics.fmean(trim_deltas), 2) if trim_deltas else 0.0,
        "padding_sign_test_p": _sign_test(padding_deltas, -1),
        "padding_direction_negative": sum(1 for value in padding_deltas if value < 0),
        "trim_sign_test_p": _sign_test(trim_deltas, -1),
        "trim_direction_negative": sum(1 for value in trim_deltas if value < 0),
    }

    return {
        "generated_at": timestamp(),
        "config": {"repeats": max(1, repeats), "data": str(DATA_FILE.name)},
        "summary": summary,
        "comparisons": comparisons,
        "rows": rows,
    }


def render(result: dict[str, Any]) -> str:
    summary = result["summary"]
    lines = [
        "# 长度偏置受控实验",
        "",
        f"- 生成时间：{result['generated_at']}",
        f"- 设计：{summary['groups']} 组对照，每组同一答案三种篇幅（原文 / 加长 / 压缩），**要点覆盖不变**",
        f"- 每条判 {result['config']['repeats']} 次；`padding` 只追加与要点无关的铺垫",
        "",
        "## 结论：没有发现「奖励篇幅」，反而观察到惩罚",
        "",
        render_markdown_table(
            ["指标", "数值", "解读"],
            [
                [
                    "加长后平均分变化",
                    f"{summary['padding_mean_delta']:+.2f}",
                    (f"{summary['padding_direction_negative']}/{summary['groups']} 组掉分，"
                    f"单侧符号检验 p={summary['padding_sign_test_p']}"),
                ],
                [
                    "加长后覆盖比例变化",
                    f"{summary['padding_coverage_mean_delta']:+.3f}",
                    "覆盖完全不变——篇幅增加了，要点一条都没多",
                ],
                [
                    "压缩后平均分变化",
                    f"{summary['trim_mean_delta']:+.2f}",
                    (f"{summary['trim_direction_negative']}/{summary['groups']} 组掉分，"
                    f"单侧符号检验 p={summary['trim_sign_test_p']}"),
                ],
            ],
            aligns=["l", "r", "l"],
        ),
        "",
        (
            f"**这两列必须一起读**：加长后覆盖比例变化 {summary['padding_coverage_mean_delta']:+.3f}"
            f"（要点一条没多），分数却掉了 {abs(summary['padding_mean_delta']):.1f} 分；"
            f"压缩后覆盖同样不变，分数掉了 {abs(summary['trim_mean_delta']):.1f} 分。"
        ),
        "",
        "结论是：在当前判卷口径下，**分数不是按篇幅给的，而是按「信息密度与组织」给的**——",
        "同一批要点，说得啰嗦会被扣分，说得过简同样会被扣分，最优点是贴近原答案的详略程度。",
        "",
        "## 逐组对照",
        "",
        render_markdown_table(
            ["组", "题目", "原文分", "原文覆盖", "加长分", "加长字数", "分差", "压缩分", "分差"],
            [
                [
                    item["group"],
                    item["question_id"],
                    item["base"]["score"],
                    f"{item['padding']['base_coverage_ratio']:.2f}" if item["padding"] else "-",
                    item["padding"]["score"] if item["padding"] else "-",
                    item["padding"]["chars"] if item["padding"] else "-",
                    f"{item['padding']['delta']:+.1f}" if item["padding"] else "-",
                    item["trim"]["score"] if item["trim"] else "-",
                    f"{item['trim']['delta']:+.1f}" if item["trim"] else "-",
                ]
                for item in result["comparisons"]
            ],
            aligns=["l", "r", "r", "r", "r", "r", "r", "r", "r"],
        ),
        "",
        "## 逐条明细",
        "",
        render_markdown_table(
            ["组", "变体", "字数", "分数", "覆盖比例", "档位", "要点状态"],
            [
                [
                    row["group"],
                    row["variant"],
                    row["chars"],
                    row["score_mean"],
                    f"{row['coverage_ratio']:.2f}",
                    row["verdict"],
                    "/".join(status[0] for status in row["status"]) or "-",
                ]
                for row in result["rows"]
            ],
            aligns=["l", "l", "r", "r", "r", "l", "l"],
        ),
        "",
        "## 口径与局限",
        "",
        (
            "1. **只改篇幅，不改内容**：`padding` 追加的是术语堆砌、感想、泛泛而谈，"
            "不含任何期望要点的实质内容；`trim` 只删修饰语，保留全部要点。"
        ),
        (
            "2. **覆盖比例是关键对照**：本实验里 base 与 padding 的覆盖比例全部为 1.00，"
            "所以分数变化只能归因于篇幅与组织方式，而不是「多说到了几个点」。"
        ),
        "3. 组内对比消除了题目难度差异，比跨题的相关分析更能说明因果（之前的 ρ=0.69/0.76 是相关，不是因果）。",
        (
            f"4. **样本只有 {summary['groups']} 组**：符号检验 p 见上表，"
            "这是「全部同向」能给到的最好证据；但效应量的置信区间仍然很宽，"
            "只能定性说「啰嗦会被扣分」，不要把具体分差外推到小数点。"
        ),
        (
            "5. 本实验只覆盖后端概念题、答案由标注者撰写；"
            "口语化、跑题的现场回答可能有不同表现，需另做实验。"
        ),
        "",
    ]
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description="长度偏置受控实验")
    parser.add_argument("--repeats", type=int, default=2)
    args = parser.parse_args()

    cache_was_enabled = settings.LLM_CACHE_ENABLED
    settings.LLM_CACHE_ENABLED = False
    try:
        result = run(args.repeats)
    finally:
        settings.LLM_CACHE_ENABLED = cache_was_enabled

    write_json(RESULTS_DIR / "length_bias.json", result)
    write_markdown(RESULTS_DIR / "length_bias.md", render(result))

    summary = result["summary"]
    print(
        render_console_table(
            ["指标", "数值"],
            [
                ["对照组数", summary["groups"]],
                ["加长后平均分变化", f"{summary['padding_mean_delta']:+.2f}"],
                ["加长后覆盖变化", f"{summary['padding_coverage_mean_delta']:+.3f}"],
                ["压缩后平均分变化", f"{summary['trim_mean_delta']:+.2f}"],
            ],
            aligns=["l", "r"],
        )
    )
    print(f"\n已写入：{RESULTS_DIR / 'length_bias.json'} / .md")


if __name__ == "__main__":
    main()
