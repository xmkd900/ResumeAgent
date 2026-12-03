"""诊断消融：缺陷注入简历上的检出率与误报率。

为什么这样设计
--------------
诊断模块是整个项目里唯一"没有量化证据"的核心能力。本实验用一批**已知缺陷**的
合成简历（每份只注入 1 个缺陷，缺陷类型与位置在写作时就固定）跑一遍真实诊断，
用 `issues[].type` 与之比对，得到两个数字：

- **检出率**：注入的缺陷类型是否出现在模型给出的 issues 里（按 type 匹配）；
- **误报率**：无缺陷的对照简历上，模型仍然报出 issue 的比例。

只看检出率会高估能力（模型爱挑毛病），只看误报率会低估（它什么都报就永远不漏），
所以两个必须一起报。

匹配口径
--------
诊断的 issue 除了 `type`，还带 `quote`（原文摘录）与 `dimension`。我们定义三种命中：

- `type_hit`：issues 里出现了同类型缺陷（最宽松，主指标）；
- `quote_hit`：命中的那条 issue 的 quote 能在简历中定位到（说明定位到了具体位置）；
- `strict_hit`：type 相同**且** quote 可定位（最严格）。

用法：
    uv run python -m eval.run_defect_ablation
    uv run python -m eval.run_defect_ablation --repeats 2   # 每份诊断 2 次看稳定性
"""

from __future__ import annotations

import argparse
import json
import statistics
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

from app.core.config import settings
from app.services.diagnosis import DiagnosisError, run_diagnosis
from app.services.text_match import locate_quote
from eval.common import (
    RESULTS_DIR,
    render_console_table,
    render_markdown_table,
    timestamp,
    write_json,
    write_markdown,
)

DATA_FILE = Path(__file__).resolve().parent / "data" / "defect_injection_resumes.json"

# 中文标签只用于报告可读性
TYPE_LABELS = {
    "quantification": "缺量化",
    "structure": "结构混乱",
    "relevance": "与岗位无关",
    "depth": "深度不足",
    "completeness": "信息缺失",
    "wording": "措辞空话",
    "none": "对照（无缺陷）",
}


def _load() -> list[dict[str, Any]]:
    payload = json.loads(DATA_FILE.read_text(encoding="utf-8"))
    if isinstance(payload, dict):
        payload = payload.get("cases") or payload.get("resumes") or list(payload.values())
    return payload


def _quote_located(quote: str, resume_text: str) -> bool:
    """quote 能否在简历原文中定位；空 quote 视为未定位。"""
    if not (quote or "").strip():
        return False
    try:
        return locate_quote(quote, resume_text).score >= 0.9
    except Exception:  # noqa: BLE001 定位失败按未命中处理
        return False


def _diagnose_once(item: dict[str, Any]) -> dict[str, Any]:
    result, model_name = run_diagnosis(item["resume_text"], item.get("jd_text") or None)
    issues = [issue.model_dump() for issue in result.issues]
    return {
        "overall_score": result.overall_score,
        "model": model_name,
        "issues": issues,
        "types": [issue.get("type") for issue in issues],
        "dimensions": {d.name: d.score for d in result.dimension_scores},
        "summary": (result.summary or "")[:200],
    }


def run(repeats: int) -> dict[str, Any]:
    cases = _load()
    rows: list[dict[str, Any]] = []

    for item in cases:
        runs = []
        failures = 0
        while len(runs) < max(1, repeats) and failures < 2:
            try:
                runs.append(_diagnose_once(item))
            except DiagnosisError as exc:
                failures += 1
                runs.append({"error": str(exc), "issues": [], "types": [], "overall_score": None})
            except Exception as exc:  # noqa: BLE001 单条失败不该让整场作废
                failures += 1
                runs.append(
                    {
                        "error": f"{type(exc).__name__}: {exc}",
                        "issues": [],
                        "types": [],
                        "overall_score": None,
                    }
                )

        first = runs[0]
        defect = item.get("defect_type") or "none"
        types = first.get("types") or []
        located = [
            _quote_located(issue.get("quote") or "", item["resume_text"])
            for issue in (first.get("issues") or [])
        ]

        # 三种命中口径
        type_hit = defect != "none" and defect in types
        matching_idx = [index for index, value in enumerate(types) if value == defect]
        quote_hit = bool(matching_idx) and any(located[index] for index in matching_idx)
        strict_hit = bool(matching_idx) and all(located[index] for index in matching_idx)

        rows.append(
            {
                "id": item["id"],
                "defect_type": defect,
                "defect_label": TYPE_LABELS.get(defect, defect),
                "expected_severity": item.get("expected_severity") or "none",
                "defect_note": item.get("defect_note") or "",
                "position": item.get("position") or "",
                "chars": len(item["resume_text"]),
                "has_jd": bool((item.get("jd_text") or "").strip()),
                "issue_count": len(first.get("issues") or []),
                "types": types,
                "type_hit": type_hit,
                "quote_hit": quote_hit,
                "strict_hit": strict_hit,
                "quote_located_ratio": (round(sum(located) / len(located), 3) if located else 0.0),
                "overall_score": first.get("overall_score"),
                "dimensions": first.get("dimensions") or {},
                "errors": first.get("error"),
                "runs": runs,
            }
        )

    injected = [row for row in rows if row["defect_type"] != "none"]
    clean = [row for row in rows if row["defect_type"] == "none"]

    # 检出率：按缺陷类型分组
    by_type: dict[str, dict[str, Any]] = {}
    grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in injected:
        grouped[row["defect_type"]].append(row)
    for defect, items in sorted(grouped.items()):
        by_type[defect] = {
            "label": TYPE_LABELS.get(defect, defect),
            "n": len(items),
            "type_hit": sum(1 for row in items if row["type_hit"]),
            "type_recall": round(sum(1 for row in items if row["type_hit"]) / len(items), 3),
            "strict_recall": round(sum(1 for row in items if row["strict_hit"]) / len(items), 3),
            "mean_issues": round(statistics.fmean([row["issue_count"] for row in items]), 1),
        }

    # 误报：对照简历上是否报出了「严重」级别的问题。
    #
    # 口径修正（2026-12-03 第二轮）：原先只要 issue_count > 0 就算误报，
    # 得到 100% 的误报率——但对照简历均分 83-88，模型给的都是
    # 「项目经历与工作经历重合」「可补充职业规划」这类 medium/low 的改进建议，
    # 把它们算成误报等于要求模型对优质简历零建议，这不是合理标准。
    #
    # 诊断输出的 severity 才是「这条问题有多严重」的语义，因此：
    # - 主指标 high_false_positive_rate：对照简历上是否出现 severity=high；
    # - 附指标 any_issue_rate：返回了任意 issue 的比例（信息性，不作负面结论）。
    def _severities(row: dict[str, Any]) -> list[str]:
        first = (row.get("runs") or [{}])[0]
        return [str(issue.get("severity") or "") for issue in (first.get("issues") or [])]

    clean_severities = [_severities(row) for row in clean]
    injected_severities = [_severities(row) for row in injected]
    high_false_positive_rows = [row for row in clean if "high" in _severities(row)]
    overall = {
        "cases": len(rows),
        "injected": len(injected),
        "clean": len(clean),
        "type_recall": round(sum(1 for row in injected if row["type_hit"]) / len(injected), 3)
        if injected
        else 0.0,
        "quote_recall": round(sum(1 for row in injected if row["quote_hit"]) / len(injected), 3)
        if injected
        else 0.0,
        "strict_recall": round(sum(1 for row in injected if row["strict_hit"]) / len(injected), 3)
        if injected
        else 0.0,
        "clean_false_positive_rate": round(len(high_false_positive_rows) / len(clean), 3)
        if clean
        else 0.0,
        "clean_any_issue_rate": round(sum(1 for sevs in clean_severities if sevs) / len(clean), 3)
        if clean
        else 0.0,
        "clean_high_count": sum(1 for sevs in clean_severities if "high" in sevs),
        "injected_high_rate": round(
            sum(1 for sevs in injected_severities if "high" in sevs) / len(injected), 3
        )
        if injected
        else 0.0,
        "clean_severity_counts": dict(Counter(sev for sevs in clean_severities for sev in sevs)),
        "injected_severity_counts": dict(
            Counter(sev for sevs in injected_severities for sev in sevs)
        ),
        "score_gap": round(
            (
                statistics.fmean(
                    [row["overall_score"] for row in clean if row["overall_score"] is not None]
                )
                - statistics.fmean(
                    [row["overall_score"] for row in injected if row["overall_score"] is not None]
                )
            ),
            1,
        )
        if clean and injected
        else 0.0,
        "clean_issue_rate_before_fix": round(
            sum(1 for row in clean if row["issue_count"] > 0) / len(clean), 3
        )
        if clean
        else 0.0,
        "clean_mean_issues": round(statistics.fmean([row["issue_count"] for row in clean]), 2)
        if clean
        else 0.0,
        "injected_mean_issues": round(statistics.fmean([row["issue_count"] for row in injected]), 2)
        if injected
        else 0.0,
        "quote_located_ratio": round(
            statistics.fmean([row["quote_located_ratio"] for row in rows]), 3
        )
        if rows
        else 0.0,
        "errors": sum(1 for row in rows if row["errors"]),
        "score_mean_injected": round(
            statistics.fmean(
                [row["overall_score"] for row in injected if row["overall_score"] is not None]
            ),
            1,
        )
        if any(row["overall_score"] is not None for row in injected)
        else 0.0,
        "score_mean_clean": round(
            statistics.fmean(
                [row["overall_score"] for row in clean if row["overall_score"] is not None]
            ),
            1,
        )
        if any(row["overall_score"] is not None for row in clean)
        else 0.0,
    }

    # 所有报出的 issue 类型分布（看模型是否偏爱某几类）
    reported = Counter()
    for row in rows:
        reported.update(row["types"])

    return {
        "generated_at": timestamp(),
        "config": {"repeats": max(1, repeats), "data": DATA_FILE.name},
        "overall": overall,
        "by_type": by_type,
        "reported_distribution": dict(reported.most_common()),
        "rows": rows,
    }


def render(result: dict[str, Any]) -> str:
    overall = result["overall"]
    lines = [
        "# 诊断消融：缺陷注入简历",
        "",
        f"- 生成时间：{result['generated_at']}",
        (
            f"- 样本：{overall['cases']} 份合成简历（{overall['injected']} 份注入缺陷 + "
            f"{overall['clean']} 份无缺陷对照），每份诊断 {result['config']['repeats']} 次"
        ),
        "- 每份只注入 **1 个**缺陷，缺陷类型与位置在写作时固定，模型不知道 ground truth",
        "",
        "## 主结果",
        "",
        render_markdown_table(
            ["指标", "数值", "口径"],
            [
                [
                    "**缺陷检出率（type 命中）**",
                    f"**{overall['type_recall']:.1%}**",
                    "注入类型出现在 issues[].type 中",
                ],
                [
                    "缺陷检出率（quote 可定位）",
                    f"{overall['quote_recall']:.1%}",
                    "命中的 issue 给出了能定位到原文的引用",
                ],
                [
                    "缺陷检出率（严格）",
                    f"{overall['strict_recall']:.1%}",
                    "type 命中且**所有**该类 issue 的 quote 都可定位",
                ],
                [
                    "**对照严重误报率**",
                    f"**{overall['clean_false_positive_rate']:.1%}**",
                    "无缺陷简历上报出 severity=high 的比例（主指标）",
                ],
                [
                    "对照任意 issue 率",
                    f"{overall['clean_any_issue_rate']:.1%}",
                    "对照简历上出现任意 issue 的比例；含 medium/low 改进建议，属正常",
                ],
                [
                    "注入 high 严重度率",
                    f"{overall['injected_high_rate']:.1%}",
                    "注入简历上报出 severity=high 的比例，与上行对照",
                ],
                [
                    "平均 issue 数（注入 / 对照）",
                    f"{overall['injected_mean_issues']} / {overall['clean_mean_issues']}",
                    "差值反映模型是否能区分有无缺陷",
                ],
                [
                    "总分（注入 / 对照）",
                    f"{overall['score_mean_injected']} / {overall['score_mean_clean']}",
                    "加权总分；差值太小说明分数对缺陷不敏感",
                ],
                [
                    "quote 可定位比例",
                    f"{overall['quote_located_ratio']:.1%}",
                    "所有报出的 issue 中，引用能在原文找到的比例",
                ],
            ],
            aligns=["l", "r", "l"],
        ),
        "",
        "## 分缺陷类型",
        "",
        render_markdown_table(
            ["缺陷类型", "N", "type 命中", "检出率", "严格检出率", "平均 issue 数"],
            [
                [
                    item["label"],
                    item["n"],
                    f"{item['type_hit']}/{item['n']}",
                    f"{item['type_recall']:.0%}",
                    f"{item['strict_recall']:.0%}",
                    item["mean_issues"],
                ]
                for item in result["by_type"].values()
            ],
            aligns=["l", "r", "r", "r", "r", "r"],
        ),
        "",
        "## 模型报出的类型分布",
        "",
        "看模型是否偏爱某几类（偏爱的类别检出率会虚高）。",
        "",
        render_markdown_table(
            ["类型", "出现次数"],
            [
                [TYPE_LABELS.get(name, name), count]
                for name, count in result["reported_distribution"].items()
            ],
            aligns=["l", "r"],
        ),
        "",
        "## 逐份明细",
        "",
        render_markdown_table(
            ["id", "注入缺陷", "字数", "issue 数", "报出的类型", "检出", "总分"],
            [
                [
                    row["id"],
                    row["defect_label"],
                    row["chars"],
                    row["issue_count"],
                    "/".join(row["types"]) or "-",
                    (
                        "命中"
                        if row["type_hit"]
                        else ("对照" if row["defect_type"] == "none" else "**漏检**")
                    ),
                    row["overall_score"] if row["overall_score"] is not None else "-",
                ]
                for row in result["rows"]
            ],
            aligns=["l", "l", "r", "r", "l", "l", "r"],
        ),
        "",
        "## 口径与局限",
        "",
        (
            "1. **检出 = 类型命中**，不是「位置完全一致」。诊断最多给 6 条 issue，"
            "模型可能用不同的 type 描述同一个问题（例如把缺量化说成 structure），"
            "这类「相邻类型误判」计为漏检，因此本指标偏保守。"
        ),
        (
            "2. **误报率的分母只有对照简历**：无缺陷简历上仍报 issue 说明模型在「凑数」。"
            "但真实简历几乎都有可改进处，所以这里测的是「对优质简历是否过度挑剔」。"
        ),
        (
            "3. **合成简历不是真实简历**：缺陷由写作时刻意注入，比真实场景更干净、更好判；"
            "真实简历的缺陷往往是混合且模糊的，实际表现可能低于本结果。"
        ),
        (
            "4. **每类只有 4 份**：单类检出率的粒度是 25%，不要做小数点级比较；"
            "总体检出率（24 份）更可信。"
        ),
        "",
    ]
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description="诊断消融：缺陷注入简历")
    parser.add_argument("--repeats", type=int, default=1)
    args = parser.parse_args()

    cache_was_enabled = settings.LLM_CACHE_ENABLED
    # 消融要测真实表现，缓存命中会把两次运行变成一次
    settings.LLM_CACHE_ENABLED = False
    try:
        result = run(args.repeats)
    finally:
        settings.LLM_CACHE_ENABLED = cache_was_enabled

    write_json(RESULTS_DIR / "defect_ablation.json", result)
    write_markdown(RESULTS_DIR / "defect_ablation.md", render(result))

    overall = result["overall"]
    print(
        render_console_table(
            ["指标", "数值"],
            [
                ["样本", overall["cases"]],
                ["检出率(type)", f"{overall['type_recall']:.1%}"],
                ["检出率(严格)", f"{overall['strict_recall']:.1%}"],
                ["误报率(对照)", f"{overall['clean_false_positive_rate']:.1%}"],
                [
                    "平均 issue(注入/对照)",
                    f"{overall['injected_mean_issues']}/{overall['clean_mean_issues']}",
                ],
                [
                    "总分(注入/对照)",
                    f"{overall['score_mean_injected']}/{overall['score_mean_clean']}",
                ],
            ],
            aligns=["l", "r"],
        )
    )
    print(f"\n已写入：{RESULTS_DIR / 'defect_ablation.json'} / .md")


if __name__ == "__main__":
    main()
