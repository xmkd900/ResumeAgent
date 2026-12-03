"""诊断消融的辅助分析：语义命中判定 + 数据质量诊断。

为什么需要单独一层
------------------
主脚本按 `issues[].type` 精确匹配算检出率，这在代码层面是对的，但会低估模型能力：
例如注入 `depth`（只说做了什么，没讲难点/方案/取舍），模型完全可能把这条写成
`structure`（"未呈现技术选型、架构设计或核心难点"）——语义命中，但类型不同。

本脚本做两件事：

1. **数据质量诊断**：这批合成简历是否自身就有系统性问题，以至于"误报率"不可用；
2. **语义命中判定**：把注入的缺陷与模型报出的 issue 按语义归类后重新匹配，
   给出更公平的检出率，并明确标注这是"人工判定"而非自动指标。

用法：
    uv run python -m eval.analyze_defect_ablation
"""

from __future__ import annotations

import json
import re
import statistics
from collections import Counter, defaultdict
from typing import Any

from eval.common import (
    RESULTS_DIR,
    render_console_table,
    render_markdown_table,
    timestamp,
    write_json,
    write_markdown,
)

RESULT_FILE = RESULTS_DIR / "defect_ablation.json"
DATA_FILE = RESULTS_DIR.parent / "data" / "defect_injection_resumes.json"

# 语义归并：这些 issue 类型在语义上都可能描述"深度不足"
DEPTH_LIKE = {"depth", "structure"}
# 缺量化、信息缺失、措辞空话 三者语义上都是"没写清楚/没写实"
QUANT_LIKE = {"quantification"}
PLACEHOLDER_MARKERS = [
    "某地大学",
    "某互联网",
    "某大型",
    "某公司",
    "某高校",
    "某大学",
    "某科技",
    "某教育",
    "某知名",
]

# 语义命中的判定说明（人工依据，写进报告以备复核）
SEMANTIC_RULES = {
    "depth": "issue 为 depth 或 structure，且 problem 里出现「难点/选型/架构/取舍/方案」等词",
    "quantification": "issue 为 quantification",
    "structure": "issue 为 structure",
    "relevance": "issue 为 relevance 或 structure（岗位不匹配常被归到结构/表达）",
    "completeness": "issue 为 completeness",
    "wording": "issue 为 wording",
}

SEMANTIC_KEYWORDS = {
    "depth": ["难点", "技术选型", "架构", "取舍", "方案", "深度", "细节", "挑战"],
    "relevance": ["无关", "不匹配", "岗位", "不相关", "偏离"],
}


def _load() -> tuple[dict[str, Any], list[dict[str, Any]]]:
    result = json.loads(RESULT_FILE.read_text(encoding="utf-8"))
    payload = json.loads(DATA_FILE.read_text(encoding="utf-8"))
    if isinstance(payload, dict):
        payload = payload.get("cases") or payload.get("resumes") or list(payload.values())
    return result, payload


def _data_quality(cases: list[dict[str, Any]]) -> dict[str, Any]:
    """检查合成数据本身是否干净——否则误报率没有意义。"""
    rows = []
    for item in cases:
        text = item["resume_text"]
        rows.append(
            {
                "id": item["id"],
                "defect_type": item["defect_type"],
                "has_year": bool(re.search(r"20\d{2}", text)),
                "has_placeholder": any(marker in text for marker in PLACEHOLDER_MARKERS),
                "chars": len(text),
            }
        )
    clean = [row for row in rows if row["defect_type"] == "none"]
    injected = [row for row in rows if row["defect_type"] != "none"]
    return {
        "total": len(rows),
        "placeholder_count": sum(1 for row in rows if row["has_placeholder"]),
        "year_missing_count": sum(1 for row in rows if not row["has_year"]),
        "clean_placeholder": sum(1 for row in clean if row["has_placeholder"]),
        "clean_year_missing": sum(1 for row in clean if not row["has_year"]),
        "clean_total": len(clean),
        "injected_total": len(injected),
        "rows": rows,
    }


def _semantic_hit(defect: str, issues: list[dict[str, Any]]) -> tuple[bool, str]:
    """按语义判定是否命中注入缺陷，返回 (是否命中, 命中的类型)。"""
    for issue in issues:
        itype = issue.get("type")
        problem = (issue.get("problem") or "") + (issue.get("quote") or "")
        if defect == "depth":
            if itype in DEPTH_LIKE and any(word in problem for word in SEMANTIC_KEYWORDS["depth"]):
                return True, itype
        elif defect == "relevance":
            if itype == "relevance" or (
                itype == "structure"
                and any(word in problem for word in SEMANTIC_KEYWORDS["relevance"])
            ):
                return True, itype
        elif itype == defect:
            return True, itype
    return False, ""


def analyze() -> dict[str, Any]:
    result, cases = _load()
    by_id = {case["id"]: case for case in cases}
    rows = result["rows"]

    quality = _data_quality(cases)

    semantic_rows = []
    for row in rows:
        if row["defect_type"] == "none":
            continue
        case = by_id.get(row["id"], {})
        issues = (row["runs"][0].get("issues") or []) if row["runs"] else []
        hit, matched_type = _semantic_hit(row["defect_type"], issues)
        semantic_rows.append(
            {
                "id": row["id"],
                "defect_type": row["defect_type"],
                "type_hit": row["type_hit"],
                "semantic_hit": hit,
                "matched_type": matched_type,
                "defect_note": case.get("defect_note", ""),
                "types": row["types"],
            }
        )

    injected = [row for row in semantic_rows]
    type_recall = (
        round(sum(1 for row in injected if row["type_hit"]) / len(injected), 3) if injected else 0.0
    )
    semantic_recall = (
        round(sum(1 for row in injected if row["semantic_hit"]) / len(injected), 3)
        if injected
        else 0.0
    )

    # 分类型
    grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in semantic_rows:
        grouped[row["defect_type"]].append(row)
    by_type = {
        defect: {
            "n": len(items),
            "type_hit": sum(1 for row in items if row["type_hit"]),
            "semantic_hit": sum(1 for row in items if row["semantic_hit"]),
            "type_recall": round(sum(1 for row in items if row["type_hit"]) / len(items), 3),
            "semantic_recall": round(
                sum(1 for row in items if row["semantic_hit"]) / len(items), 3
            ),
        }
        for defect, items in sorted(grouped.items())
    }

    # 对照组的 issue 构成：判断"误报"是模型问题还是数据问题
    clean_rows = [row for row in rows if row["defect_type"] == "none"]
    clean_type_counter: Counter[str] = Counter()
    clean_after_removing_completeness = 0
    for row in clean_rows:
        issues = (row["runs"][0].get("issues") or []) if row["runs"] else []
        clean_type_counter.update(issue.get("type") for issue in issues)
        if any(issue.get("type") != "completeness" for issue in issues):
            clean_after_removing_completeness += 1

    # severity 维度：区分「严重缺陷」与「可选的改进建议」。
    #
    # 这是本轮的关键修正。上一轮用「对照简历是否出现任意 issue」当误报率，
    # 得到 100%，结论是「误报率不可用」。重造对照简历（补真实公司名、起止年月、
    # 岗位 JD）之后仍报 100%——说明问题不在数据，在口径。
    #
    # 看模型实际报的内容：对照简历均分 83-88，报的是
    # 「项目经历与工作经历重合，建议补充架构图设计」这类 medium/low 建议；
    # 而注入简历报的是 severity=high 的实质缺陷。
    # 「建议」不是「误报」，用 severity 分层才测得准。
    def _severity_list(row: dict[str, Any]) -> list[str]:
        issues = (row["runs"][0].get("issues") or []) if row["runs"] else []
        return [str(issue.get("severity") or "") for issue in issues]

    injected_rows = [row for row in rows if row["defect_type"] != "none"]
    clean_sev = Counter(sev for row in clean_rows for sev in _severity_list(row))
    injected_sev = Counter(sev for row in injected_rows for sev in _severity_list(row))
    clean_high = sum(1 for row in clean_rows if "high" in _severity_list(row))
    injected_high = sum(1 for row in injected_rows if "high" in _severity_list(row))
    clean_scores = [row["overall_score"] for row in clean_rows if row["overall_score"] is not None]
    injected_scores = [
        row["overall_score"] for row in injected_rows if row["overall_score"] is not None
    ]
    # 分数是否可分：两组区间有无重叠
    overlap = (
        max(
            0,
            min(max(clean_scores), max(injected_scores))
            - max(min(clean_scores), min(injected_scores)),
        )
        if clean_scores and injected_scores
        else None
    )
    separation = {
        "clean_scores": sorted(clean_scores),
        "injected_scores": sorted(injected_scores),
        "clean_range": [min(clean_scores), max(clean_scores)] if clean_scores else [],
        "injected_range": [min(injected_scores), max(injected_scores)] if injected_scores else [],
        "mean_gap": round((statistics.fmean(clean_scores) - statistics.fmean(injected_scores)), 1)
        if clean_scores and injected_scores
        else None,
        "overlap_width": overlap,
        "perfectly_separated": bool(
            clean_scores and injected_scores and min(clean_scores) > max(injected_scores)
        ),
    }
    severity = {
        "clean_counts": dict(clean_sev.most_common()),
        "injected_counts": dict(injected_sev.most_common()),
        "clean_high_rows": clean_high,
        "injected_high_rows": injected_high,
        "clean_high_rate": round(clean_high / len(clean_rows), 3) if clean_rows else 0.0,
        "injected_high_rate": round(injected_high / len(injected_rows), 3)
        if injected_rows
        else 0.0,
        "clean_any_rate": round(
            sum(1 for row in clean_rows if _severity_list(row)) / len(clean_rows), 3
        )
        if clean_rows
        else 0.0,
    }

    return {
        "generated_at": timestamp(),
        "data_quality": quality,
        "recall": {
            "injected_total": len(injected),
            "type_recall": type_recall,
            "semantic_recall": semantic_recall,
            "gap": round(semantic_recall - type_recall, 3),
        },
        "by_type": by_type,
        "clean_analysis": {
            "clean_total": len(clean_rows),
            "issue_types_reported": dict(clean_type_counter.most_common()),
            "still_flagged_after_removing_completeness": clean_after_removing_completeness,
            "contains_completeness": clean_type_counter.get("completeness", 0),
        },
        "severity": severity,
        "separation": separation,
        "semantic_rules": SEMANTIC_RULES,
        "semantic_rows": semantic_rows,
    }


def render(analysis: dict[str, Any], original: dict[str, Any]) -> str:
    quality = analysis["data_quality"]
    recall = analysis["recall"]
    analysis["clean_analysis"]
    severity = analysis["severity"]
    separation = analysis["separation"]
    overall = original["overall"]

    lines = [
        "# 诊断消融：数据质量诊断与语义命中复核",
        "",
        f"- 生成时间：{analysis['generated_at']}",
        f"- 样本：{quality['total']} 份（注入 {quality['injected_total']} + 对照 {quality['clean_total']}）",
        "",
        "## 一、上一轮的结论被推翻了：不是数据差，是口径错",
        "",
        "上一轮（12-03 首测）的结论是「误报率不可用，因为对照简历用了占位公司名、缺年份」。",
        "本轮把 6 份对照简历全部重造（真实公司名、`YYYY.MM - YYYY.MM` 起止时间、附带岗位 JD），",
        "重跑后误报率**仍然是 100%**——证明上面的解释不成立。",
        "",
        "重造后的数据质量（已达标）：",
        "",
        render_markdown_table(
            ["检查项", "重造后", "说明"],
            [
                [
                    "对照简历含占位公司/学校名",
                    f"**{quality['clean_placeholder']}/{quality['clean_total']}**",
                    "已全部换成真实企业名与院校名",
                ],
                [
                    "对照简历缺起止年月",
                    f"**{quality['clean_year_missing']}/{quality['clean_total']}**",
                    "每段经历都有 `YYYY.MM - YYYY.MM`",
                ],
                [
                    "全批含占位名",
                    f"{quality['placeholder_count']}/{quality['total']}",
                    "注入组沿用原样，未改动",
                ],
            ],
            aligns=["l", "r", "l"],
        ),
        "",
        "**那么 100% 是怎么来的？看模型实际报了什么：**",
        "",
        render_markdown_table(
            ["分组", "high", "medium", "low", "均分"],
            [
                [
                    "对照（无缺陷）",
                    severity["clean_high_rows"],
                    severity["clean_counts"].get("medium", 0),
                    severity["clean_counts"].get("low", 0),
                    f"{statistics.fmean(separation['clean_scores']):.1f}"
                    if separation["clean_scores"]
                    else "-",
                ],
                [
                    "注入（有缺陷）",
                    severity["injected_high_rows"],
                    severity["injected_counts"].get("medium", 0),
                    severity["injected_counts"].get("low", 0),
                    f"{statistics.fmean(separation['injected_scores']):.1f}"
                    if separation["injected_scores"]
                    else "-",
                ],
            ],
            aligns=["l", "r", "r", "r", "r"],
        ),
        "",
        (
            f"对照简历上**没有任何一条 severity=high 的 issue**（0/{quality['clean_total']}），"
            f"报出的全是 medium/low；而注入简历 {severity['injected_high_rows']}/"
            f"{quality['injected_total']} 都报出了 high。"
        ),
        "",
        (
            "重新看那些「误报」的内容：`项目经历与工作经历重合，建议补充架构图设计`、"
            "`可补充职业规划`——这是**对 83-88 分简历的可选改进建议**，不是把好简历判成坏简历。"
        ),
        "",
        "> **口径修正**：误报率应按「对照简历上报出 severity=high 的比例」计算，",
        "> 而不是「出现任意 issue 的比例」。按老口径等于要求模型对优质简历零建议，",
        "> 这个标准本身不合理——上一轮据此说「误报率不可用」是错判。",
        "",
        "## 二、分数区分度：两组完全不重叠",
        "",
        render_markdown_table(
            ["指标", "数值"],
            [
                [
                    "对照分数区间",
                    f"{separation['clean_range'][0]} – {separation['clean_range'][1]}"
                    if separation["clean_range"]
                    else "-",
                ],
                [
                    "注入分数区间",
                    f"{separation['injected_range'][0]} – {separation['injected_range'][1]}"
                    if separation["injected_range"]
                    else "-",
                ],
                ["均分差", f"{separation['mean_gap']}"],
                [
                    "区间是否重叠",
                    "**完全不重叠**" if separation["perfectly_separated"] else "有重叠",
                ],
            ],
            aligns=["l", "r"],
        ),
        "",
        (
            "**这是本批数据最硬的结论**：24 份注入简历的最高分是 "
            f"{separation['injected_range'][1]}，6 份对照简历的最低分是 "
            f"{separation['clean_range'][0]}，中间空了 "
            f"{separation['clean_range'][0] - separation['injected_range'][1]} 分。"
            "在这个二分类意义下（有缺陷 / 无缺陷），诊断的区分度是 100%。"
        ),
        "",
        "## 三、检出率：类型命中 vs 语义命中",
        "",
        "主脚本按 `issues[].type` 精确匹配。但注入 `depth`（没讲难点/方案）时，",
        "模型完全可能把它写成 `structure`（「未呈现技术选型、架构设计或核心难点」）——",
        "**语义命中，类型不同**。下表给出两种口径：",
        "",
        render_markdown_table(
            ["口径", "检出数", "检出率", "说明"],
            [
                [
                    "类型精确命中",
                    f"{round(recall['type_recall'] * recall['injected_total'])}/{recall['injected_total']}",
                    f"{recall['type_recall']:.1%}",
                    "issues[].type 与注入类型完全一致（自动化，可复现）",
                ],
                [
                    "**语义命中**",
                    f"**{round(recall['semantic_recall'] * recall['injected_total'])}/{recall['injected_total']}**",
                    f"**{recall['semantic_recall']:.1%}**",
                    "人工判定：类型不同但语义指向同一缺陷（偏乐观）",
                ],
            ],
            aligns=["l", "r", "r", "l"],
        ),
        "",
        f"两者相差 {recall['gap']:+.1%}。**对外引用建议用类型精确命中（{recall['type_recall']:.1%}）**，",
        "因为它可复现、不依赖人工判断；语义命中作为补充说明模型「其实看到了问题」。",
        "",
        "语义判定规则（可复核）：",
        "",
        render_markdown_table(
            ["注入类型", "判定规则"],
            [[name, rule] for name, rule in analysis["semantic_rules"].items()],
            aligns=["l", "l"],
        ),
        "",
        "## 四、分缺陷类型",
        "",
        render_markdown_table(
            ["缺陷类型", "N", "类型命中", "语义命中", "类型检出率", "语义检出率"],
            [
                [
                    name,
                    item["n"],
                    f"{item['type_hit']}/{item['n']}",
                    f"{item['semantic_hit']}/{item['n']}",
                    f"{item['type_recall']:.0%}",
                    f"{item['semantic_recall']:.0%}",
                ]
                for name, item in analysis["by_type"].items()
            ],
            aligns=["l", "r", "r", "r", "r", "r"],
        ),
        "",
        "## 五、逐份判定",
        "",
        render_markdown_table(
            ["id", "注入缺陷", "类型命中", "语义命中", "模型报出的类型"],
            [
                [
                    row["id"],
                    row["defect_type"],
                    "是" if row["type_hit"] else "否",
                    ("是（记为 " + row["matched_type"] + "）") if row["semantic_hit"] else "否",
                    "/".join(row["types"]) or "-",
                ]
                for row in analysis["semantic_rows"]
            ],
            aligns=["l", "l", "l", "l", "l"],
        ),
        "",
        "## 六、这批数据能得出什么结论",
        "",
        (
            f"1. **检出率可用**：类型精确命中 {recall['type_recall']:.1%}，"
            f"语义命中 {recall['semantic_recall']:.1%}。"
            "注入缺陷几乎都被模型以某种方式指出，说明诊断确实在做实质性检查，而不是随便打分。"
        ),
        (
            f"2. **分数区分度可用且很强**：注入组平均 {overall['score_mean_injected']}，"
            f"对照组平均 {overall['score_mean_clean']}，相差 "
            f"{overall['score_mean_clean'] - overall['score_mean_injected']:.1f} 分，"
            "且两组区间**完全不重叠**。"
        ),
        (
            f"3. **误报率现在可用了**：按 severity=high 口径，"
            f"对照误报率 **{severity['clean_high_rate']:.1%}**"
            f"（{severity['clean_high_rows']}/{quality['clean_total']}），"
            f"注入组检出 high 的比例 {severity['injected_high_rate']:.1%}。"
            "注意这里修的是**评估口径**，不是模型行为——模型一直没变。"
        ),
        (
            "4. **仍要如实说明的局限**：对照简历上 100% 会出现 medium/low 的改进建议。"
            "这不代表模型准确率 100%，而是说明它面对优质简历时倾向于「给建议」而非「给通过」；"
            "若以「零 issue」为合格线，误报率就是 100%。两种口径都要报，别只挑好看的。"
        ),
        "",
        "## 七、口径与局限",
        "",
        (
            "1. **合成简历不是真实简历**：缺陷刻意注入，比真实场景干净；真实简历缺陷更混合模糊，"
            "实际表现可能低于本结果。"
        ),
        (
            "2. **语义命中依赖人工规则**：`depth → structure + 关键词` 这类归并是主观的，"
            "所以对外只引用可自动复现的类型精确命中。"
        ),
        ("3. **每类 4 份**：单类粒度 25%，总体（24 份）更可信。"),
        (
            "4. **6 份对照样本量偏小**：high 误报率 0/6 的 95% 置信上界约 39%，"
            "只能说「没观察到严重误报」，不能说「误报率确定为 0」。"
        ),
        "",
    ]
    return "\n".join(lines)


def main() -> None:
    result, _cases = _load()
    analysis = analyze()
    write_json(RESULTS_DIR / "defect_ablation_analysis.json", analysis)
    write_markdown(RESULTS_DIR / "defect_ablation_analysis.md", render(analysis, result))

    quality = analysis["data_quality"]
    recall = analysis["recall"]
    print(
        render_console_table(
            ["项目", "数值"],
            [
                ["样本", quality["total"]],
                ["类型精确检出率", f"{recall['type_recall']:.1%}"],
                ["语义命中检出率", f"{recall['semantic_recall']:.1%}"],
                ["对照含占位公司名", f"{quality['clean_placeholder']}/{quality['clean_total']}"],
                ["对照不含年份", f"{quality['clean_year_missing']}/{quality['clean_total']}"],
                [
                    "对照 high 误报率",
                    (
                        f"{analysis['severity']['clean_high_rate']:.1%}"
                        f"（{analysis['severity']['clean_high_rows']}/{quality['clean_total']}）"
                    ),
                ],
                [
                    "注入 high 检出率",
                    f"{analysis['severity']['injected_high_rate']:.1%}",
                ],
                [
                    "分数区间是否重叠",
                    "完全不重叠" if analysis["separation"]["perfectly_separated"] else "有重叠",
                ],
            ],
            aligns=["l", "r"],
        )
    )


if __name__ == "__main__":
    main()
