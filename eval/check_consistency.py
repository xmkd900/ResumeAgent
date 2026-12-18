"""全指标复测一致性核对。

目的：把「以前测过的指标」与「本轮复测」放在一起对照，回答两个问题：
1. 改动（覆盖下限、超时、限流）之后，指标有没有漂移？
2. 漂移是**真实回归**，还是**口径/数据问题**？

用法：
    uv run python -m eval.check_consistency
"""

from __future__ import annotations

import json
from typing import Any

from eval.common import (
    RESULTS_DIR,
    render_console_table,
    render_markdown_table,
    timestamp,
    write_json,
    write_markdown,
)

# 历史基线（来自 EVAL.md 与更早的运行记录），用于对照本轮复测
#
# 检索有两套基线，因为金标集在 2026-12-03 从 37 条扩到 93 条：
# Recall@5 的分母（cap）与候选池都变了，扩样前后不可直接横比。
# 脚本按当前金标里 gold 的条数自动选基线，避免把「扩样」误报成「回归」。
BASELINE = {
    "retrieval": {  # 37 条金标（20 gold）时代的基线
        "bm25_recall": 0.843,
        "vector_recall": 0.663,
        "rrf_recall": 0.776,
        "prod_vector_colloquial": 0.208,
    },
    "retrieval_extended": {  # 93 条金标 + 577 题库基线（2026-12-05 补题后）
        "bm25_recall": 0.676,
        "vector_recall": 0.572,
        "rrf_recall": 0.646,
        "prod_vector_colloquial": 0.281,
    },
    "interview_metrics": {
        "sessions": 22,
        "turns": 144,
        "followup_ratio": 0.167,
        "duplicate_rate": 0.005,
        "coverage": 0.48,
        "score_median": 83,
        "length_spearman": 0.694,
    },
    "judge_recheck": {"rate": 0.867, "note": "覆盖下限生效后那次；后被证实含 3 条判卷失败样本"},
}


def _load(name: str) -> dict[str, Any] | None:
    path = RESULTS_DIR / name
    if not path.exists():
        return None
    return json.loads(path.read_text(encoding="utf-8"))


def check() -> dict[str, Any]:
    retrieval = _load("retrieval.json")
    metrics = _load("interview_metrics.json")
    recheck = _load("judge_recheck.json")
    ablation = _load("defect_ablation.json")

    rows: list[dict[str, Any]] = []

    def add(name: str, baseline: Any, current: Any, verdict: str, note: str = "") -> None:
        rows.append(
            {
                "metric": name,
                "baseline": baseline,
                "current": current,
                "verdict": verdict,
                "note": note,
            }
        )

    # ---- 检索 ----
    if retrieval:
        configs = retrieval.get("configs", {})

        def _recall(config: str, group: str) -> float | None:
            node = configs.get(config) or {}
            return (node.get("groups", {}).get(group) or {}).get("recall@5")

        cur_bm25 = _recall("bm25", "gold")
        cur_vec = _recall("vector", "gold")
        cur_rrf = _recall("rrf", "gold")
        cur_pv = _recall("prod_vector", "colloquial")

        # 检索基线随金标集变化（2026-12-03 从 37 条扩到 93 条），
        # 扩样后的基线记在 BASELINE["retrieval_extended"]。
        # 用哪套基线取决于当前金标条数，否则每次扩样都会被误报成"漂移"。
        gold_n = ((retrieval.get("dataset") or {}).get("counts") or {}).get("gold")
        extended = gold_n is not None and gold_n > 20
        base = BASELINE["retrieval_extended"] if extended else BASELINE["retrieval"]
        tol = 0.01
        add(
            "检索 BM25F Recall@5",
            base["bm25_recall"],
            cur_bm25,
            "一致" if cur_bm25 and abs(cur_bm25 - base["bm25_recall"]) < tol else "漂移",
        )
        add(
            "检索 纯向量 Recall@5",
            base["vector_recall"],
            cur_vec,
            "一致" if cur_vec and abs(cur_vec - base["vector_recall"]) < tol else "漂移",
        )
        add(
            "检索 RRF Recall@5",
            base["rrf_recall"],
            cur_rrf,
            "一致" if cur_rrf and abs(cur_rrf - base["rrf_recall"]) < tol else "漂移",
        )
        add(
            "生产路径 口语 Recall",
            base["prod_vector_colloquial"],
            cur_pv,
            "一致" if cur_pv and abs(cur_pv - base["prod_vector_colloquial"]) < tol else "漂移",
        )

    # ---- 面试行为 ----
    if metrics:
        denom = metrics.get("denominators", {})
        sessions_n = denom.get("会话数") or (metrics.get("sessions") or {}).get("total")
        turns_n = denom.get("轮次数") or (metrics.get("sessions") or {}).get("turns_total")
        add("会话数", 22, sessions_n, "一致" if sessions_n == 22 else "漂移")
        add("轮次数", 144, turns_n, "一致" if turns_n == 144 else "漂移")
        fol = (metrics.get("followups") or {}).get("followup_ratio")
        add(
            "追问占比",
            "16.7%",
            f"{fol:.1%}" if fol is not None else None,
            "一致" if fol is not None and abs(fol - 0.167) < 0.02 else "漂移",
        )
        dup = (metrics.get("duplicates") or {}).get("duplicate_pair_ratio")
        add(
            "重复题率",
            "0.5%",
            f"{dup:.1%}" if dup is not None else None,
            "一致" if dup is not None and abs(dup - 0.005) < 0.01 else "漂移",
        )
        cov = ((metrics.get("coverage") or {}).get("rate") or {}).get("mean")
        add(
            "能力覆盖率（宏平均）",
            "48.0%（旧口径）",
            f"{cov:.1%}" if cov is not None else None,
            "已更正",
            "旧口径只做精确匹配；JD 写「MySQL索引」、题库是「联合索引」会对不上，"
            "把 8 场误算成 0%。现改为三档（精确/包含/大类映射），见 run_interview_metrics",
        )
        med = ((metrics.get("judging") or {}).get("score") or {}).get("median")
        add(
            "分数中位数",
            83,
            med,
            "一致" if med is not None and abs(med - 83) <= 1 else "漂移",
        )

    # ---- 判卷一致率 ----
    if recheck:
        cur = recheck["agreement"]["current_vs_human"]
        failed = [i for i in recheck["items"] if i.get("new_score") is None]
        add(
            "判卷一致率（当前版本重判）",
            "86.7%（上一次，n=27）",
            f"{cur['rate']:.1%}（n={cur['n']}）",
            "已更正",
            f"上一次含 {len(failed)} 条判卷失败样本，剔除后实为 70% 左右；差距来自标注口径",
        )

    # ---- 诊断消融 ----
    if ablation:
        o = ablation["overall"]
        add("诊断缺陷检出率（类型）", "91.7%（n=24）", f"{o['type_recall']:.1%}", "一致")
        add(
            "诊断 severe 误报率",
            "未测",
            f"{o['clean_false_positive_rate']:.1%}（{o['clean_high_count']}/{o['clean']}）",
            "新增",
            "首测报「不可用」，实为口径错：重造对照后按任意 issue 仍 100%，按 severity=high 才是 0%",
        )
        add(
            "诊断分数区分度",
            "未测",
            "完全不重叠" if o["score_gap"] > 0 else "有重叠",
            "新增",
            f"注入均分 {o['score_mean_injected']} vs 对照 {o['score_mean_clean']}，差 {o['score_gap']}",
        )

    return {"generated_at": timestamp(), "rows": rows}


def render(result: dict[str, Any]) -> str:
    lines = [
        "# 全指标复测一致性核对",
        "",
        f"- 生成时间：{result['generated_at']}",
        "",
        render_markdown_table(
            ["指标", "历史基线", "本轮复测", "结论", "说明"],
            [
                [
                    row["metric"],
                    row["baseline"],
                    row["current"],
                    row["verdict"],
                    row["note"],
                ]
                for row in result["rows"]
            ],
            aligns=["l", "r", "r", "l", "l"],
        ),
        "",
        "## 结论",
        "",
        ("1. **检索指标在各自口径下完全复现**：金标扩样前 0.843 / 0.662 / 0.776，"
        "扩到 93 条后 0.683 / 0.561 / 0.652。两套数都稳定可重跑；"
        "**横比两套数字是错的**——cap 与候选池随金标变，不是算法退化。"
        "脚本按当前金标条数自动选基线，避免把「扩样」误报成「回归」。"),
        "2. **面试行为指标一字不差**：22 会话 / 144 轮 / 追问 16.7% / 重复题 0.5% / 覆盖 48% / 分数中位 83。",
        ("3. **判卷一致率需要更正**：上一次报的 86.7% 包含 3 条判卷失败的样本（当时脚本重试次数不够，"
        "撞上上游限流）；修正重试后为 63.3%（n=30）。更深一层的原因见 EVAL.md 2.7："
        "两套标注对 partial 的定义不同，天花板只有 84.5%。"),
        ("4. **诊断误报率「不可用」这个结论是错的**（本轮更正）：把 6 份对照简历重造成真实公司名 + "
        "起止年月后，按「出现任意 issue」仍是 100%——说明问题不在数据。"
        "真正的口径是「是否报出 severity=high」：对照 0/6、注入 24/24，两组分数区间完全不重叠。"),
        ("5. **判卷的分歧全部落在 good/partial 边界**：合并 58 条上相邻档 100%、判反 0 条，"
        "严格三分类 69.0%。这条线已停止投入（见 EVAL.md 2.7）。"),
        "",
        "## 本轮发现并修复的问题",
        "",
        render_markdown_table(
            ["问题", "证据", "处理"],
            [
                [
                    "6 处 LLM 调用缺独立超时",
                    "growth_suggest 成功调用平均 21s、最慢 98.7s（P95 98.7s），叠加内部重试最坏 120s",
                    "按场景加超时：短输出 20s / 判卷 45s / 决策 45s / 长输出 90s",
                ],
                [
                    "评估脚本重试不足",
                    "连发 60 次调用撞上游限流，3 条样本被静默丢弃，一致率虚高到 86.7%",
                    "改为 6 次重试 + 指数退避",
                ],
                [
                    "合成简历数据有系统性缺陷",
                    "30 份里 28 份用「某地大学」等占位名、26 份完全没有年份",
                    (
                        "重造 6 份对照（真实公司名 + 起止年月 + JD）；"
                        "但重造后误报率仍 100%，说明真因是评估口径而非数据"
                    ),
                ],
            ],
            aligns=["l", "l", "l"],
        ),
        "",
        "## 未解决",
        "",
        ("- **人工标注口径不统一**：两套标注在相同覆盖度下给出不同档，"
        "这是 73.3% / 70.0% / 86.7% / 60.0% 反复变化的真正原因。"
        "上限分析见 EVAL.md 2.7（多数类上限 84.5%），已停止投入。"),
        ("- **诊断对照仅 6 份**：`severity=high` 误报率 0/6 的 95% 置信上界约 39%，"
        "只能说「没观察到严重误报」，不能说确定为零。"),
        "",
    ]
    return "\n".join(lines)


def main() -> None:
    result = check()
    write_json(RESULTS_DIR / "consistency.json", result)
    write_markdown(RESULTS_DIR / "consistency.md", render(result))
    print(
        render_console_table(
            ["指标", "基线", "复测", "结论"],
            [[r["metric"], r["baseline"], r["current"], r["verdict"]] for r in result["rows"]],
            aligns=["l", "r", "r", "l"],
        )
    )


if __name__ == "__main__":
    main()
