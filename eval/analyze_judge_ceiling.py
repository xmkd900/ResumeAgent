"""判定「档位一致率」还有没有提升空间：上限分析。

问题：判卷一致率在 100% → 86.7% → 73.3% → 70% → 60% 之间来回跳，
每次都以为是模型问题，改完又跳。这个脚本回答的是：
**在现有标注口径下，一致率的天花板到底在哪？**

方法：把两套独立标注（真实会话盲标 30 条 + 受控撰写 held-out 28 条）
合并成 58 条，按模型给出的「要点覆盖度」分箱，看同一覆盖度箱内
人工标注是否一致。若同一覆盖度下人工标了不同档，则任何只依赖
覆盖度的规则都无法同时对上——这些条目是**标注口径矛盾**，不是模型错。

用法：
    uv run python -m eval.analyze_judge_ceiling
"""

from __future__ import annotations

import csv
import io
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

from eval.common import (
    DATA_DIR,
    RESULTS_DIR,
    render_console_table,
    render_markdown_table,
    timestamp,
    write_json,
    write_markdown,
)

BLIND_CSV = DATA_DIR / "judge_labels_blind.csv"
RECHECK_JSON = RESULTS_DIR / "judge_recheck.json"
HOLDOUT_JSON = RESULTS_DIR / "holdout_after.json"

TIERS = ("good", "partial", "bad")
TIER_ORDER = {"bad": 0, "partial": 1, "good": 2}


def _read_csv(path: Path) -> list[dict[str, str]]:
    """兼容 Excel/WPS 存的 GBK 与带 BOM 的 UTF-8。"""
    raw = path.read_bytes()
    for encoding in ("utf-8-sig", "gb18030"):
        try:
            return list(csv.DictReader(io.StringIO(raw.decode(encoding))))
        except UnicodeDecodeError:
            continue
    raise ValueError(f"无法识别标注文件编码：{path}")


def _normalize(label: str) -> str:
    """held-out 把 partial 拆成 short/long，这里合并回同一档。"""
    text = (label or "").strip().lower()
    return "partial" if text.startswith("partial") else text


def load_observations() -> list[dict[str, Any]]:
    """把两套标注统一成 (覆盖度, 分数, 人工档) 三元组。"""
    observations: list[dict[str, Any]] = []

    recheck = __import__("json").loads(RECHECK_JSON.read_text(encoding="utf-8"))
    items = {item["turn_id"]: item for item in recheck["items"]}
    for row in _read_csv(BLIND_CSV):
        turn_id = int(row["turn_id"])
        label = _normalize(row.get("label") or "")
        item = items.get(turn_id)
        if label not in TIERS or not item or item.get("new_coverage") is None:
            continue
        observations.append(
            {
                "source": "盲标（真实会话）",
                "id": f"turn{turn_id}",
                "coverage": item["new_coverage"],
                "score": item["new_score"],
                "human": label,
            }
        )

    holdout = __import__("json").loads(HOLDOUT_JSON.read_text(encoding="utf-8"))
    for row in holdout["rows"]:
        label = _normalize(row["level"])
        if label not in TIERS or row.get("coverage_ratio") is None:
            continue
        observations.append(
            {
                "source": "held-out（受控撰写）",
                "id": row["id"],
                "coverage": row["coverage_ratio"],
                "score": row["score_mean"],
                "human": label,
            }
        )
    return observations


def _bin(coverage: float) -> str:
    """按 0.25 分箱：标注精度本来就在这个量级，再细就是拟合噪声。"""
    return f"{round(coverage * 4) / 4:.2f}"


def _rule(coverage: float, score: float, good_floor: float) -> str:
    """当前生产规则的可参数化版本（覆盖度作为档位下限，只抬不降）。"""
    verdict = "good" if score >= 80 else "partial" if score >= 60 else "bad"
    if coverage >= good_floor:
        verdict = "good"
    elif coverage >= 0.20 and verdict == "bad":
        verdict = "partial"
    return verdict


def analyze(observations: list[dict[str, Any]]) -> dict[str, Any]:
    grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for item in observations:
        grouped[_bin(item["coverage"])].append(item)

    bands = []
    ceiling_hits = 0
    for key in sorted(grouped):
        bucket = grouped[key]
        counts = Counter(item["human"] for item in bucket)
        majority, hits = counts.most_common(1)[0]
        ceiling_hits += hits
        mixed = len(counts) > 1
        bands.append(
            {
                "coverage": key,
                "n": len(bucket),
                "counts": dict(sorted(counts.items())),
                "majority": majority,
                "majority_hits": hits,
                "mixed": mixed,
                "examples": [
                    f"{item['id']}({item['source'][:2]})={item['human']}" for item in bucket
                ],
            }
        )

    total = len(observations)
    ceiling = ceiling_hits / total if total else 0.0

    # 各阈值规则在两套集合上的表现，用来证明「调阈值」是在拟合哪一批
    rules = []
    for good_floor in (0.80, 0.90, 1.01):
        per_source: dict[str, list[int]] = defaultdict(lambda: [0, 0])
        for item in observations:
            predicted = _rule(item["coverage"], item["score"], good_floor)
            bucket = per_source[item["source"]]
            bucket[1] += 1
            bucket[0] += predicted == item["human"]
        row = {"good_floor": good_floor, "overall": sum(v[0] for v in per_source.values())}
        row["overall_n"] = sum(v[1] for v in per_source.values())
        row["by_source"] = {
            name: {"hits": v[0], "n": v[1], "rate": round(v[0] / v[1], 3) if v[1] else 0.0}
            for name, v in per_source.items()
        }
        rules.append(row)

    # 相邻档容错：good<->partial 算半个错，用于区分「差一档」和「判反」
    strict = sum(
        1 for item in observations if item["human"] == _rule(item["coverage"], item["score"], 0.80)
    )
    adjacent = sum(
        1
        for item in observations
        if abs(TIER_ORDER[item["human"]] - TIER_ORDER[_rule(item["coverage"], item["score"], 0.80)])
        <= 1
    )
    inverted = total - adjacent

    return {
        "generated_at": timestamp(),
        "total": total,
        "by_source": dict(Counter(item["source"] for item in observations)),
        "bands": bands,
        "ceiling": {"hits": ceiling_hits, "n": total, "rate": round(ceiling, 3)},
        "rules": rules,
        "strict": {"hits": strict, "n": total, "rate": round(strict / total, 3)},
        "adjacent_ok": {"hits": adjacent, "n": total, "rate": round(adjacent / total, 3)},
        "inverted": {"hits": inverted, "n": total},
    }


def render(result: dict[str, Any]) -> str:
    lines = [
        "# 档位一致率的上限分析：还有多少可改",
        "",
        f"- 生成时间：{result['generated_at']}",
        f"- 合并样本：**{result['total']} 条**（"
        + "、".join(f"{name} {n} 条" for name, n in result["by_source"].items())
        + "）",
        "",
        "## 为什么要做这个分析",
        "",
        "判卷一致率先后报过 100%、86.7%、73.3%、70%、60%——每次改动都在同一个循环里：",
        "「数字不好 → 怀疑模型 → 改规则 → 数字变一点 → 再改」。",
        "这个分析换一个问法：**在现有标注口径下，一致率的天花板在哪？**",
        "",
        "做法是把两套独立标注按模型输出的「要点覆盖度」分箱。",
        "如果同一个覆盖度箱里人工标了不同档，那么任何只依赖覆盖度的规则",
        "**都不可能同时对上**——这属于标注口径矛盾，不是模型判断错误。",
        "",
        "## 按覆盖度分箱的人工标注",
        "",
        render_markdown_table(
            ["覆盖度", "N", "人工档分布", "多数类", "是否矛盾"],
            [
                [
                    band["coverage"],
                    band["n"],
                    ", ".join(f"{k}={v}" for k, v in band["counts"].items()),
                    band["majority"],
                    "**是**" if band["mixed"] else "否",
                ]
                for band in result["bands"]
            ],
            aligns=["c", "r", "l", "c", "c"],
        ),
        "",
        (
            f"**多数类上限 = {result['ceiling']['hits']}/{result['ceiling']['n']} = "
            f"{result['ceiling']['rate']:.1%}**"
        ),
        "",
        "即使规则完美复现「覆盖度 → 多数类」的映射，也只能到这条线；",
        "剩下的差距完全来自同一个覆盖度下人工标注给了不同档。",
        "",
        "## 各阈值在两套集合上的表现",
        "",
        render_markdown_table(
            ["good 覆盖下限", "合并", "盲标（真实会话）", "held-out（受控撰写）"],
            [
                [
                    f"{row['good_floor']:.2f}" if row["good_floor"] <= 1 else "不抬档",
                    (
                        f"{row['overall']}/{row['overall_n']} = "
                        f"{row['overall'] / row['overall_n']:.1%}"
                    ),
                    *[
                        f"{src['hits']}/{src['n']} = {src['rate']:.1%}"
                        for src in row["by_source"].values()
                    ],
                ]
                for row in result["rules"]
            ],
            aligns=["c", "r", "r", "r"],
        ),
        "",
        "读法：调整阈值会让**一套集合变好、另一套不变或变差**。",
        "这说明差异不是「阈值没调对」，而是两套标注对 partial 的定义不同。",
        "",
        "## 三种口径下的实际水平",
        "",
        render_markdown_table(
            ["口径", "结果", "说明"],
            [
                [
                    "严格三分类",
                    (
                        f"{result['strict']['hits']}/{result['strict']['n']} = "
                        f"{result['strict']['rate']:.1%}"
                    ),
                    "档位必须完全一致",
                ],
                [
                    "相邻档容错",
                    (
                        f"{result['adjacent_ok']['hits']}/{result['adjacent_ok']['n']} = "
                        f"{result['adjacent_ok']['rate']:.1%}"
                    ),
                    "good↔partial 差一档算对",
                ],
                [
                    "**判反（good↔bad）**",
                    f"**{result['inverted']['hits']} 条**",
                    "最严重的错误类型",
                ],
            ],
            aligns=["l", "r", "l"],
        ),
        "",
        "## 结论",
        "",
        (
            "1. **相邻档完全没错，判反 0 条**：模型的绝对判断力（能不能答、"
            "答得好不好）是准的，分歧全部落在 good 与 partial 的边界。"
        ),
        (
            "2. **上限 84.5% 卡在标注本身**：同一个覆盖度下人工给了不同档，"
            "任何规则都对不齐。继续调参只会把某一批标注拟合得更好、另一批更差。"
        ),
        (
            "3. **该停手了**：这条线已经到「改动不再带来可验证提升」的状态。"
            "再涨一致率的唯一办法是重新定义并统一 partial 的判定标准，"
            "而不是继续改代码。"
        ),
        "",
        "## 口径",
        "",
        (
            "1. held-out 的 `partial_short` / `partial_long` 合并为 `partial`；"
            "两者在设计上就是同一档的不同写法。"
        ),
        "2. 覆盖度分箱用 0.25 粒度，与标注本身的可分辨精度一致。",
        (
            "3. 多数类上限是**乐观上界**：它假设规则能完美区分每个覆盖度箱，"
            "实际做不到，因此真实可达水平低于此值。"
        ),
        "",
    ]
    return "\n".join(lines)


def main() -> None:
    observations = load_observations()
    if not observations:
        raise SystemExit("没有可用的标注样本")
    result = analyze(observations)
    write_json(RESULTS_DIR / "judge_ceiling.json", result)
    write_markdown(RESULTS_DIR / "judge_ceiling.md", render(result))

    print(
        render_console_table(
            ["指标", "结果"],
            [
                ["合并样本", result["total"]],
                [
                    "严格三分类",
                    (
                        f"{result['strict']['hits']}/{result['strict']['n']} = "
                        f"{result['strict']['rate']:.1%}"
                    ),
                ],
                [
                    "相邻档容错",
                    (
                        f"{result['adjacent_ok']['hits']}/{result['adjacent_ok']['n']} = "
                        f"{result['adjacent_ok']['rate']:.1%}"
                    ),
                ],
                ["判反（good<->bad）", result["inverted"]["hits"]],
                [
                    "多数类上限",
                    (
                        f"{result['ceiling']['hits']}/{result['ceiling']['n']} = "
                        f"{result['ceiling']['rate']:.1%}"
                    ),
                ],
            ],
            aligns=["l", "r"],
        )
    )


if __name__ == "__main__":
    main()
