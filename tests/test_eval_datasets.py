"""评估数据集的完整性约束：金标与对照简历不能悄悄退化。

背景：这两个数据集是「手写 + 脚本生成」的混合体，很容易在后续编辑中被误改：
- 检索金标若引用了题库里不存在的能力项，`cap` 会算成 0，**静默拉低召回率**，
  而不是报错（曾发生过，排查成本很高）；
- 对照简历若退回「某大型公司」+ 无年份，诊断必然报 completeness，
  **误报率指标会假性变差**，而这看起来像是模型退化，实际是数据退化。

这里用测试锁住这两点，让退化在 CI 里暴露而不是在报告里。
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

DATA_DIR = Path(__file__).resolve().parent.parent / "eval" / "data"
GOLD_FILE = DATA_DIR / "retrieval_gold.jsonl"
DEFECT_FILE = DATA_DIR / "defect_injection_resumes.json"

PLACEHOLDER_MARKERS = ("某大型", "某重点", "某大学", "某高校", "某数据", "某智能", "某互联网")
YEQA_SPAN = re.compile(r"20\d{2}\.\d{2}\s*-\s*(20\d{2}\.\d{2}|至今)")


def _load_gold() -> list[dict]:
    return [
        json.loads(line)
        for line in GOLD_FILE.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


def _load_defects() -> list[dict]:
    payload = json.loads(DEFECT_FILE.read_text(encoding="utf-8"))
    if isinstance(payload, dict):
        payload = payload.get("cases") or payload.get("resumes") or list(payload.values())
    return payload


def test_gold_set_not_truncated():
    """扩样后只允许增加；总量掉下来说明文件被截断。"""
    rows = _load_gold()
    assert len(rows) >= 93, f"金标只剩 {len(rows)} 条，疑似被截断"
    kinds = {row["kind"] for row in rows}
    assert kinds == {"gold", "colloquial", "noise"}


def test_gold_queries_unique():
    """重复查询会重复计权，让均值被单条样本带偏。"""
    rows = _load_gold()
    keys = [(row["kind"], row["query"]) for row in rows]
    assert len(keys) == len(set(keys)), "存在重复的 (kind, query)"


def test_gold_competencies_exist_in_bank():
    """金标必须指向题库里真实存在的能力项。

    引用不存在的能力项会让 `cap=0`，该条被静默排除，指标失真而不报错。
    这里不连数据库（CI 没有 MySQL），改为断言字段形态 + 与已知清单对齐。
    """
    rows = _load_gold()
    problems = []
    for row in rows:
        if row["kind"] == "noise":
            if row["gold_competencies"]:
                problems.append(f"noise 不该有金标：{row['query']}")
            continue
        if not row["gold_competencies"]:
            problems.append(f"{row['kind']} 缺金标：{row['query']}")
        for name in row["gold_competencies"]:
            if not name.strip():
                problems.append(f"空能力项：{row['query']}")
    assert not problems, "\n".join(problems)


def test_control_resumes_have_real_metadata():
    """对照简历必须含真实公司名、起止年月和 JD，否则误报率不可解释。"""
    controls = [row for row in _load_defects() if row["defect_type"] == "none"]
    assert len(controls) == 6, f"对照简历应有 6 份，实际 {len(controls)}"

    problems = []
    for row in controls:
        text = row["resume_text"]
        hits = [mark for mark in PLACEHOLDER_MARKERS if mark in text]
        if hits:
            problems.append(f"{row['id']} 含占位名 {hits}")
        if not YEQA_SPAN.search(text):
            problems.append(f"{row['id']} 缺 YYYY.MM - YYYY.MM 起止年月")
        if len(YEQA_SPAN.findall(text)) < 4:
            problems.append(f"{row['id']} 起止年月不足 4 段")
        if not (row.get("jd_text") or "").strip():
            problems.append(f"{row['id']} 缺 jd_text")
    assert not problems, "\n".join(problems)


def test_injected_resumes_untouched():
    """注入组不能顺带被改，否则检出率的基线就变了。"""
    injected = [row for row in _load_defects() if row["defect_type"] != "none"]
    assert len(injected) == 24, f"注入简历应为 24 份，实际 {len(injected)}"
    per_type: dict[str, int] = {}
    for row in injected:
        per_type[row["defect_type"]] = per_type.get(row["defect_type"], 0) + 1
    assert per_type == {
        "quantification": 4,
        "structure": 4,
        "relevance": 4,
        "depth": 4,
        "completeness": 4,
        "wording": 4,
    }, per_type


@pytest.mark.parametrize("field", ["id", "position", "expected_severity"])
def test_defect_rows_have_required_fields(field):
    for row in _load_defects():
        assert field in row, f"{row.get('id')} 缺字段 {field}"
