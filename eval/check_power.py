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


def _mde(win: int, lose: int) -> tuple[int, float, int]:
    """达到 p<0.05 需要的最少胜场、对应胜率、还差几条。

    用于判断「继续扩样本是否有意义」：如果观测胜率离所需胜率很远，
    说明效应本身小，扩样本也未必能测出来。
    """
    n = win + lose
    if n == 0:
        return (0, 0.0, 0)
    target = next((k for k in range(n // 2 + 1, n + 1) if sign_test(k, n - k) < 0.05), n)
    return (target, target / n, max(0, target - win))


def _r(result: dict[str, Any], index: int, key: str, default: Any = "-") -> Any:
    """安全取第 index 条检索对比的字段，避免报告渲染因缺字段崩溃。"""
    items = result.get("retrieval") or []
    if index >= len(items):
        return default
    return items[index].get(key, default)


def _metric(result: dict[str, Any], name: str, field: str) -> str:
    """按指标名取展示用文本，避免报告里写死历史数字。"""
    for item in result.get("metrics") or []:
        if item.get("name") != name:
            continue
        if field == "rate_text":
            return f"{item['rate']:.1%}（{item['k']}/{item['n']}）"
        return f"{item['ci'][0]:.1%} – {item['ci'][1]:.1%}"
    return "-"


def _mde_text(result: dict[str, Any]) -> str:
    item = (result.get("retrieval") or [{}])[0]
    win = item.get("win", 0)
    lose = item.get("lose", 0)
    if win + lose == 0:
        return "-"
    return f"{win}/{win + lose} = {win / (win + lose):.1%}"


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
            target, target_rate, gap = _mde(win, lose)
            retrieval_findings.append(
                {
                    "comparison": label,
                    "n": len(keys),
                    "win": win,
                    "lose": lose,
                    "tie": tie,
                    "p": round(p, 3),
                    "significant": p < 0.05,
                    "mde_wins": target,
                    "mde_rate": round(target_rate, 3),
                    "mde_gap": gap,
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
        (
            f"**怎么读**：判卷一致率 "
            f"{_metric(result, '判卷一致率（真实回答重判）', 'rate_text')} 的区间是 "
            f"{_metric(result, '判卷一致率（真实回答重判）', 'ci_text')}。"
            "区间越宽，说明真实水平的可能范围越大，单点数字越不该被当成结论引用。"
        ),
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
        (
            f"- `BM25F vs 纯向量`：赢 {_r(result, 1, 'win')} / 输 {_r(result, 1, 'lose')} / "
            f"平 {_r(result, 1, 'tie')}，**p={_r(result, 1, 'p')} 显著**。"
            "「BM25F 明显优于纯向量」这个结论**站得住**。"
        ),
        (
            f"- `BM25F vs RRF`：赢 {_r(result, 0, 'win')} / 输 {_r(result, 0, 'lose')} / "
            f"平 {_r(result, 0, 'tie')}，**p={_r(result, 0, 'p')} 不显著**。"
            f"金标（n={_r(result, 0, 'n')}）中两者打平的有 {_r(result, 0, 'tie')} 条，"
            "「RRF 不如 BM25F」这个结论**统计上仍然站不住**。"
        ),
        "",
        "**把金标从 37 条扩到 93 条后，这个结论没有被推翻，反而更清楚了：**",
        "",
        (
            f"BM25F 对 RRF 的胜率是 {_mde_text(result)}。也就是说，"
            "两者只在约六成的分歧查询上分出高下，而整体 Recall@5 差 "
            f"{_r(result, 0, 'delta'):+.3f}。"
        ),
        "",
        "判断「要不要继续扩样本」看最小可检测效应：",
        "",
        render_markdown_table(
            ["对比", "非平局 n", "观测胜率", "达到 p<0.05 需要的胜率", "还差几条"],
            [
                [
                    item["comparison"],
                    item["win"] + item["lose"],
                    f"{item['win'] / max(1, item['win'] + item['lose']):.1%}",
                    f"{item.get('mde_rate', 0):.1%}",
                    item.get("mde_gap", 0),
                ]
                for item in result["retrieval"]
            ],
            aligns=["l", "r", "r", "r", "r"],
        ),
        "",
        (
            f"读法：`BM25F vs RRF` 要再赢 {_r(result, 0, 'mde_gap')} 条才显著。"
            f"观测胜率 {_mde_text(result)}，距离显著的门槛（"
            f"{_r(result, 0, 'mde_rate')}）不远，"
            "所以结论是「**分不出高下**」而不是「BM25F 更好」——"
            "两者整体 Recall@5 只差 "
            f"{_r(result, 0, 'delta'):+.3f}，属于工程上可忽略的量级。"
            "既然效果不明确、RRF 又多一路依赖，保留更简单的纯 BM25F 是合理取舍。"
        ),
        "",
        (
            "> 对外应说「在 93 条金标上未观察到 RRF 优于 BM25F（"
            f"p={_r(result, 0, 'p')}，{_r(result, 0, 'tie')} 条打平），故保留更简单的纯 BM25F」，"
            "而不是「RRF 更差」。工程决策不变，但结论强度必须降级。"
        ),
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
                    "检索金标（93 条，69 gold）",
                    69,
                    "**够**",
                    (
                        "已能测出「BM25F 显著优于纯向量」（p=0.001）"
                        "并判定 RRF 差异不显著；扩样本不再是瓶颈"
                    ),
                ],
                [
                    "判卷一致率（58 条合并）",
                    58,
                    "**不够**",
                    "严格三分类 CI 宽约 23pt；且口径矛盾使上限只到 84.5%（见 EVAL 2.7）",
                ],
                [
                    "诊断消融（24 注入 + 6 对照）",
                    24,
                    "**勉强**",
                    "总检出率可信（95.8%），但单类只有 4 份；high 误报率 0/6 的置信上界约 39%",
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
        (
            "1. **判卷这条线已停止投入**（2026-12-03）：58 条合并样本上多数类上限只到 84.5%，"
            "卡点是同一个覆盖度下人工标了不同档。加样本、调阈值都过不去；"
            "唯一出路是重写 partial 判定标准并整套重标，属标注工作而非代码工作。"
            "详见 EVAL.md 2.7。"
        ),
        "",
        (
            "2. **检索金标已扩到 93 条，这件事做完了**：结论是「BM25F 显著优于纯向量」"
            "（p=0.001）而「RRF 与 BM25F 分不出高下」（p=0.256，31 条打平）。"
            "继续扩样本意义有限——效应本身就只有 0.03 的 Recall@5 差。"
        ),
        "",
        (
            "3. **诊断的误报率口径已修正**：对照简历重造成真实公司名 + 起止年月后，"
            "「出现任意 issue」仍是 100%，说明问题不在数据。真正的口径是"
            "「是否报出 severity=high」——按此口径误报率 0/6，注入组 24/24 报 high，"
            "两组分数区间完全不重叠（83-88 vs 9-62）。"
        ),
        "",
        (
            "4. **不建议为了「数据量大」去刷面试记录**：行为指标已经是描述性的，"
            "堆到 200 场不会让结论更可信，只会增加演示数据的比例。"
        ),
        "",
        "## 六、一个诚实的自我评价",
        "",
        (
            "本项目在**系统正确性**上有强证据（211 个测试、状态机恢复、幂等、IDOR 防护），"
            "在**检索与诊断**上有中等证据（可复现的离线指标，检索已能用配对检验下结论、"
            "诊断两组分数完全不重叠），"
            "在**判卷语义质量**上只有弱证据（附近档全对但严格三分类受标注口径限制，"
            "上限 84.5%）。"
        ),
        "",
        (
            "简历上应据此分级表述：前两类可以给具体数字，第三类应写成"
            "「建立了可复现的评估流水线并据此定位并修复了档位规则缺陷」，"
            "而不是给一个精确到小数点的准确率。"
        ),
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
                [
                    m["name"],
                    f"{m['rate']:.1%}",
                    f"{m['ci'][0]:.0%}–{m['ci'][1]:.0%}",
                    f"{m['width']:.0%}",
                ]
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
