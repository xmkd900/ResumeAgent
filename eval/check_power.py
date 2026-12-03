"""样本量是否足够支撑量化结论——用统计方法实测，而不是凭经验判断。

回答三个问题：
1. 当前各指标的置信区间有多宽？
2. 哪些结论在现有样本量下**统计上站不住**？
3. 要得到可信结论，各指标至少需要多少样本？

用法：
    uv run python -m eval.check_power
"""

from __future__ import annotations

import json
import math
from typing import Any

from eval.common import (
    RESULTS_DIR,
    render_console_table,
    render_markdown_table,
    timestamp,
    write_json,
    write_markdown,
)


def wilson(k: int, n: int, z: float = 1.96) -> tuple[float, float]:
    """Wilson 置信区间：小样本 + 比例接近 0/1 时比正态近似可靠。"""
    if n == 0:
        return (0.0, 1.0)
    p = k / n
    denom = 1 + z * z / n
    center = (p + z * z / (2 * n)) / denom
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / denom
    return (max(0.0, center - half), min(1.0, center + half))


def sign_test(win: int, lose: int) -> float:
    """配对符号检验：只有方向、不管幅度。"""
    n = win + lose
    if n == 0:
        return 1.0
    k = max(win, lose)
    return sum(math.comb(n, i) for i in range(k, n + 1)) / 2**n


def _load(name: str) -> dict[str, Any] | None:
    path = RESULTS_DIR / name
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None


def analyze() -> dict[str, Any]:
    # ---- 1) 各指标的置信区间 ----
    metrics: list[dict[str, Any]] = []

    def add(name: str, k: int | None, n: int | None, note: str = "") -> None:
        if k is None or n is None or n == 0:
            return
        lo, hi = wilson(k, n)
        metrics.append(
            {
                "name": name,
                "k": k,
                "n": n,
                "rate": round(k / n, 3),
                "ci": [round(lo, 3), round(hi, 3)],
                "width": round(hi - lo, 3),
                "note": note,
            }
        )

    recheck = _load("judge_recheck.json")
    if recheck:
        cur = recheck["agreement"]["current_vs_human"]
        add("判卷一致率（真实回答重判）", cur["hits"], cur["n"], "语义判断，最难")

    holdout = _load("holdout_after.json")
    if holdout:
        agg = holdout["agreement"]
        add("判卷一致率（held-out 撰写）", agg["hits"], agg["n"], "受控撰写")

    ablation = _load("defect_ablation.json")
    if ablation:
        o = ablation["overall"]
        add(
            "诊断缺陷检出率",
            round(o["type_recall"] * o["injected"]),
            o["injected"],
            "类型精确匹配",
        )

    # ---- 2) 检索：配对检验 ----
    retrieval = _load("retrieval.json")
    retrieval_findings: list[dict[str, Any]] = []
    if retrieval:
        configs = retrieval["configs"]

        def per_case(config: str, kind: str) -> dict[str, float]:
            out: dict[str, float] = {}
            for case in configs.get(config, {}).get("cases", []):
                if case.get("kind") != kind:
                    continue
                cap = case.get("cap") or 0
                if cap <= 0:
                    continue
                hits = sum(
                    1
                    for q in (case.get("returned") or [])
                    if q.get("competency") in case["gold_competencies"]
                )
                out[case["query"]] = hits / cap
            return out

        gold_a = per_case("bm25", "gold")
        for other, label in (("rrf", "BM25F vs RRF"), ("vector", "BM25F vs 纯向量")):
            gold_b = per_case(other, "gold")
            keys = [key for key in gold_a if key in gold_b]
            win = sum(1 for key in keys if gold_a[key] > gold_b[key])
            lose = sum(1 for key in keys if gold_a[key] < gold_b[key])
            tie = len(keys) - win - lose
            p = sign_test(win, lose)
            retrieval_findings.append(
                {
                    "comparison": label,
                    "n": len(keys),
                    "win": win,
                    "lose": lose,
                    "tie": tie,
                    "p": round(p, 3),
                    "significant": p < 0.05,
                    "delta": round(
                        configs["bm25"]["groups"]["gold"]["recall@5"]
                        - configs[other]["groups"]["gold"]["recall@5"],
                        3,
                    ),
                }
            )

    # ---- 3) 达到目标精度所需样本量 ----
    def n_for_width(target_width: float, p: float = 0.8, z: float = 1.96) -> int:
        """给定目标 CI 宽度，反推所需 n（Wilson 近似）。"""
        n = 1
        while n < 20000:
            lo, hi = wilson(round(p * n), n, z)
            if hi - lo <= target_width:
                return n
            n += 5
        return n

    sample_targets = [
        {
            "goal": "区分 70% vs 80%（差距 10pt）",
            "n": n_for_width(0.10),
            "note": "CI 半宽 <10pt 才能区分",
        },
        {
            "goal": "区分 75% vs 85%（差距 10pt，高基线）",
            "n": n_for_width(0.10, 0.85),
            "note": "高基线更省样本",
        },
        {
            "goal": "报出 ±10pt 精度的总体一致率",
            "n": n_for_width(0.20),
            "note": "CI 总宽 20pt",
        },
    ]

    return {
        "generated_at": timestamp(),
        "metrics": metrics,
        "retrieval": retrieval_findings,
        "sample_targets": sample_targets,
    }


def render(result: dict[str, Any]) -> str:
    lines = [
        "# 样本量够不够：实测而非估计",
        "",
        f"- 生成时间：{result['generated_at']}",
        "",
        "## 一、当前各指标的置信区间",
        "",
        "同一个观测值，样本量越小，真实值的可能范围越宽。下表是各指标的 95% Wilson 区间：",
        "",
        render_markdown_table(
            ["指标", "观测", "95% CI", "CI 宽度", "说明"],
            [
                [
                    item["name"],
                    f"{item['rate']:.1%}（{item['k']}/{item['n']}）",
                    f"{item['ci'][0]:.1%} – {item['ci'][1]:.1%}",
                    f"{item['width']:.1%}",
                    item["note"],
                ]
                for item in result["metrics"]
            ],
            aligns=["l", "r", "r", "r", "l"],
        ),
        "",
        ("**怎么读**：判卷一致率 60.0%（n=30）的区间是 42%–75%。"
        "意味着这个系统真实水平可能在 42%（很差）也可能在 75%（还行），"
        "**n=30 不足以区分这两者**。"),
        "",
        "## 二、检索：哪些结论站不住",
        "",
        "检索的 Recall@5 是逐条查询算的，可以做**配对符号检验**——比整体均值更能说明问题：",
        "",
        render_markdown_table(
            ["对比", "N", "前者赢", "前者输", "平", "差值", "p 值", "结论"],
            [
                [
                    item["comparison"],
                    item["n"],
                    item["win"],
                    item["lose"],
                    item["tie"],
                    f"{item['delta']:+.3f}",
                    item["p"],
                    "显著" if item["significant"] else "**不显著**",
                ]
                for item in result["retrieval"]
            ],
            aligns=["l", "r", "r", "r", "r", "r", "r", "l"],
        ),
        "",
        "**这是本轮最重要的自我纠正**：",
        "",
        ("- `BM25F vs 纯向量`：赢 13 / 输 3 / 平 4，**p=0.011 显著**。"
        "「BM25F 明显优于纯向量」这个结论**站得住**。"),
        ("- `BM25F vs RRF`：赢 7 / 输 3 / 平 10，**p=0.172 不显著**。"
        "20 条金标里有 10 条两者打平，「RRF 不如 BM25F」这个结论**统计上站不住**。"),
        "",
        ("> 这不代表 RRF 更好，而是**现在的数据分不出高下**。"
        "对外应说「在 37 条金标上未观察到 RRF 优于 BM25F（p=0.17），故保留更简单的纯 BM25F」，"
        "而不是「RRF 更差」。"),
        "",
        "## 三、各指标需要多少样本",
        "",
        render_markdown_table(
            ["目标", "所需 n", "说明"],
            [[item["goal"], item["n"], item["note"]] for item in result["sample_targets"]],
            aligns=["l", "r", "l"],
        ),
        "",
        "## 四、结论：哪些指标够，哪些不够",
        "",
        render_markdown_table(
            ["指标", "当前 n", "够不够", "理由"],
            [
                [
                    "题库规模（522 道 / 132 能力项）",
                    522,
                    "**够**",
                    "每个能力项 ≥3 道，BM25F 排序有足够候选；这也是为什么检索指标最稳定",
                ],
                [
                    "知识库（170 条 / 20 文档）",
                    170,
                    "**够**",
                    "只用于「讲解」而非判卷，召回要求低，且有题库兜底",
                ],
                [
                    "检索金标（37 条，20 gold）",
                    20,
                    "**勉强**",
                    "能测出「BM25F 优于纯向量」，但分不出 RRF 差异；扩到 60+ 才能下结论",
                ],
                [
                    "判卷一致率（30 条）",
                    30,
                    "**不够**",
                    "CI 宽 30pt，且标注口径本身未统一；这是当前最弱的指标",
                ],
                [
                    "诊断消融（24 注入 + 6 对照）",
                    24,
                    "**勉强**",
                    "总检出率可信（91.7%），但单类只有 4 份、粒度 25%；误报率完全不可用",
                ],
                [
                    "面试行为（22 场 / 144 轮）",
                    144,
                    "**够**",
                    "行为统计是描述性的（题数、追问比、重复率），不需要推断到总体",
                ],
                [
                    "成本/延迟（838 次调用）",
                    838,
                    "**够**",
                    "P50/P95 在大样本下稳定；单场成本只有 1 个样本，但那是演示性质",
                ],
            ],
            aligns=["l", "r", "l", "l"],
        ),
        "",
        "## 五、给你的建议（按性价比排序）",
        "",
        ("1. **不要再扩判卷标注了**——在口径没统一前，30 条和 100 条会得出同样混乱的结论。"
        "先花 1 小时把「什么算 partial」写成明确规则（例如：覆盖 ≥0.8 一律 good），"
        "再按规则一次性重标，比加样本更有效。"),
        "",
        ("2. **检索金标值得扩**：从 37 条扩到 60-80 条（约 1 小时人工），"
        "就能把「RRF 到底差不差」从 p=0.17 推到可判定。这是投入产出比最高的一项。"),
        "",
        ("3. **诊断消融的对照组要重造**：现在 6 份对照都缺年份、用占位公司名，"
        "模型报 completeness 是对的。重造 6 份含真实公司名与起止时间的对照（约 1 小时），"
        "误报率这个指标才能启用。"),
        "",
        ("4. **不建议为了「数据量大」去刷面试记录**：行为指标已经是描述性的，"
        "堆到 200 场不会让结论更可信，只会增加演示数据的比例。"),
        "",
        "## 六、一个诚实的自我评价",
        "",
        ("本项目在**系统正确性**上有强证据（203 个测试、状态机恢复、幂等、IDOR 防护），"
        "在**检索与诊断**上有中等证据（可复现的离线指标），"
        "在**判卷语义质量**上只有弱证据（n=30、CI 宽、标注口径不稳）。"),
        "",
        ("简历上应据此分级表述：前两类可以给具体数字，第三类应写成"
        "「建立了可复现的评估流水线并据此定位并修复了档位规则缺陷」，"
        "而不是给一个精确到小数点的准确率。"),
        "",
    ]
    return "\n".join(lines)


def main() -> None:
    result = analyze()
    write_json(RESULTS_DIR / "power.json", result)
    write_markdown(RESULTS_DIR / "power.md", render(result))
    print(
        render_console_table(
            ["指标", "观测", "95% CI", "宽度"],
            [
                [m["name"], f"{m['rate']:.1%}", f"{m['ci'][0]:.0%}–{m['ci'][1]:.0%}", f"{m['width']:.0%}"]
                for m in result["metrics"]
            ],
            aligns=["l", "r", "r", "r"],
        )
    )
    print()
    for item in result["retrieval"]:
        print(
            f"  {item['comparison']}: 赢{item['win']} 输{item['lose']} 平{item['tie']} "
            f"p={item['p']} → {'显著' if item['significant'] else '不显著'}"
        )


if __name__ == "__main__":
    main()
