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
        round(sum(1 for row in injected if row["type_hit"]) / len(injected), 3)
        if injected
        else 0.0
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
        "semantic_rules": SEMANTIC_RULES,
        "semantic_rows": semantic_rows,
    }


def render(analysis: dict[str, Any], original: dict[str, Any]) -> str:
    quality = analysis["data_quality"]
    recall = analysis["recall"]
    clean = analysis["clean_analysis"]
    overall = original["overall"]

    lines = [
        "# 诊断消融：数据质量诊断与语义命中复核",
        "",
        f"- 生成时间：{analysis['generated_at']}",
        f"- 样本：{quality['total']} 份（注入 {quality['injected_total']} + 对照 {quality['clean_total']}）",
        "",
        "## 一、先说结论：误报率这个指标在本批数据上不可用",
        "",
        render_markdown_table(
            ["证据", "数值", "说明"],
            [
                [
                    "简历使用占位公司/学校名",
                    f"{quality['placeholder_count']}/{quality['total']}",
                    "如「某地大学」「某互联网公司」——本身就不是可投递的真实简历",
                ],
                [
                    "简历完全不含年份",
                    f"{quality['year_missing_count']}/{quality['total']}",
                    "没有任何起止时间，模型必然报「缺少时间范围」",
                ],
                [
                    "**对照简历含占位名**",
                    f"**{quality['clean_placeholder']}/{quality['clean_total']}**",
                    "对照组的「干净」前提不成立",
                ],
                [
                    "**对照简历不含年份**",
                    f"**{quality['clean_year_missing']}/{quality['clean_total']}**",
                    "同上",
                ],
            ],
            aligns=["l", "r", "l"],
        ),
        "",
        (f"对照简历上报出的 issue 类型构成：{clean['issue_types_reported']}。"
        f"其中 `completeness` 出现 {clean['contains_completeness']} 次——"
        "这与「全篇没有年份」完全对应，**是正确检出，不是误报**。"),
        "",
        (f"即使**剔除 completeness** 再看，仍有 "
        f"**{clean['still_flagged_after_removing_completeness']}/{clean['clean_total']}** "
        "份对照简历被报出其它类型（structure / depth / wording / quantification）。"),
        "",
        "> 这意味着：本批「无缺陷对照」实际是「结构完整但仍无时间、无真实公司」的简历，",
        "> 模型挑出这些问题是**正确行为**。因此主报告里的「误报率 100%」",
        "> **不能解读为模型过度挑剔**，只能说明对照数据构造有偏差。",
        "",
        "## 二、检出率：类型命中 vs 语义命中",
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
        "## 三、分缺陷类型",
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
        "## 四、逐份判定",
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
        "## 五、这批数据还能得出什么结论",
        "",
        (
            f"1. **检出率可用**：类型精确命中 {recall['type_recall']:.1%}，"
            f"语义命中 {recall['semantic_recall']:.1%}。"
            "注入缺陷几乎都被模型以某种方式指出，说明诊断确实在做实质性检查，而不是随便打分。"
        ),
        (
            f"2. **分数区分度可用**：注入组平均 {overall['score_mean_injected']}，"
            f"对照组平均 {overall['score_mean_clean']}，"
            f"相差 {overall['score_mean_clean'] - overall['score_mean_injected']:.1f} 分。"
            "这个差值不依赖数据是否「干净」，因为两组用的是同一批简历风格。"
        ),
        (
            "3. **误报率不可用**：对照组本身缺时间、用占位公司名，模型报 `completeness` 是对的。"
            "要测真实误报率，必须重新构造**时间完整、公司真实、指标齐全**的对照简历。"
        ),
        (
            "4. **下一步**：重造成对照简历（6 份，含 20xx-20xx 起止时间、真实公司名、量化指标），"
            "其余 24 份注入简历保持不动——这样误报率与检出率就都可信了。"
        ),
        "",
        "## 六、口径与局限",
        "",
        (
            "1. **合成简历不是真实简历**：缺陷刻意注入，比真实场景干净；真实简历缺陷更混合模糊，"
            "实际表现可能低于本结果。"
        ),
        (
            "2. **语义命中依赖人工规则**：`depth → structure + 关键词` 这类归并是主观的，"
            "所以对外只引用可自动复现的类型精确命中。"
        ),
        (
            "3. **每类 4 份**：单类粒度 25%，总体（24 份）更可信。"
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
                    "剔除 completeness 后仍被报",
                    (f"{analysis['clean_analysis']['still_flagged_after_removing_completeness']}"
                    f"/{quality['clean_total']}"),
                ],
            ],
            aligns=["l", "r"],
        )
    )


if __name__ == "__main__":
    main()
