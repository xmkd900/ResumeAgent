"""检索评估的公共工具：金标读写、Markdown/控制台表格与时间戳。"""

from __future__ import annotations

import json
import unicodedata
from collections.abc import Iterable, Sequence
from datetime import datetime
from pathlib import Path
from typing import Any

EVAL_DIR = Path(__file__).resolve().parent
DATA_DIR = EVAL_DIR / "data"
RESULTS_DIR = EVAL_DIR / "results"
DEFAULT_DATASET = DATA_DIR / "retrieval_gold.jsonl"

VALID_KINDS = ("gold", "colloquial", "noise")
VALID_DOMAINS = ("backend", "frontend", "agent", "common")


def load_cases(path: str | Path = DEFAULT_DATASET) -> list[dict[str, Any]]:
    """读取 jsonl 金标集，逐行校验字段并保持文件顺序。"""
    dataset = Path(path)
    if not dataset.is_file():
        raise FileNotFoundError(f"金标集不存在：{dataset}")

    cases: list[dict[str, Any]] = []
    with dataset.open("r", encoding="utf-8") as handle:
        for lineno, raw in enumerate(handle, 1):
            line = raw.strip()
            if not line:
                continue
            try:
                item = json.loads(line)
            except json.JSONDecodeError as exc:
                raise ValueError(f"{dataset}:{lineno} 不是合法 JSON：{exc}") from exc
            if not isinstance(item, dict):
                raise TypeError(f"{dataset}:{lineno} 必须是 JSON 对象")

            kind = item.get("kind")
            if kind not in VALID_KINDS:
                raise ValueError(f"{dataset}:{lineno} kind={kind!r}，应为 {VALID_KINDS}")
            domain = item.get("domain")
            if domain not in VALID_DOMAINS:
                raise ValueError(f"{dataset}:{lineno} domain={domain!r}，应为 {VALID_DOMAINS}")
            query = str(item.get("query") or "").strip()
            if not query:
                raise ValueError(f"{dataset}:{lineno} query 不能为空")
            gold = item.get("gold_competencies") or []
            if not isinstance(gold, list) or not all(isinstance(name, str) for name in gold):
                raise ValueError(f"{dataset}:{lineno} gold_competencies 必须是字符串数组")

            cases.append(
                {
                    "kind": kind,
                    "domain": domain,
                    "query": query,
                    "gold_competencies": list(gold),
                }
            )

    if not cases:
        raise ValueError(f"金标集为空：{dataset}")
    return cases


def timestamp() -> str:
    """本地时区的 ISO 时间戳，精确到秒。"""
    return datetime.now().astimezone().isoformat(timespec="seconds")


def write_json(path: str | Path, payload: Any) -> Path:
    """写 UTF-8 JSON（保留中文），自动创建父目录。"""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    serialized = json.dumps(payload, ensure_ascii=False, indent=2)
    target.write_text(serialized + "\n", encoding="utf-8")
    return target


def write_text(path: str | Path, text: str) -> Path:
    """写 UTF-8 文本，自动创建父目录，保证以换行结尾。"""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text if text.endswith("\n") else text + "\n", encoding="utf-8")
    return target


def write_markdown(path: str | Path, text: str) -> Path:
    """写 Markdown 报告（实现与 write_text 相同，单独命名以表意）。"""
    return write_text(path, text)


def _cell(value: Any) -> str:
    """表格单元格：转义竖线，压掉换行。"""
    text = "" if value is None else str(value)
    return text.replace("|", "\\|").replace("\n", " ")


def render_markdown_table(
    headers: Sequence[str],
    rows: Iterable[Sequence[Any]],
    *,
    aligns: Sequence[str] | None = None,
) -> str:
    """渲染 GitHub Markdown 表格；aligns 用 l/c/r 控制每列对齐。"""
    header = list(headers)
    if aligns is None:
        aligns = ["l"] * len(header)
    marks = {"l": ":---", "c": ":---:", "r": "---:"}
    lines = [
        "| " + " | ".join(_cell(cell) for cell in header) + " |",
        "| " + " | ".join(marks.get(align, "---") for align in aligns) + " |",
    ]
    for row in rows:
        lines.append("| " + " | ".join(_cell(cell) for cell in row) + " |")
    return "\n".join(lines)


def display_width(text: str) -> int:
    """终端显示宽度：中日韩全角字符按 2 列计算。"""
    return sum(2 if unicodedata.east_asian_width(ch) in {"W", "F"} else 1 for ch in text)


def _pad(text: str, width: int, align: str = "l") -> str:
    gap = max(0, width - display_width(text))
    if align == "r":
        return " " * gap + text
    if align == "c":
        left = gap // 2
        return " " * left + text + " " * (gap - left)
    return text + " " * gap


def render_console_table(
    headers: Sequence[str],
    rows: Iterable[Sequence[Any]],
    *,
    aligns: Sequence[str] | None = None,
    sep: str = "  ",
) -> str:
    """渲染按显示宽度对齐的控制台表格（不依赖第三方表格库）。"""
    header = [_cell(cell) for cell in headers]
    body = [[_cell(cell) for cell in row] for row in rows]
    aligns = list(aligns) if aligns else ["l"] * len(header)
    widths = [
        max(display_width(row[index]) for row in [header, *body]) for index in range(len(header))
    ]
    lines = [sep.join(_pad(cell, widths[i], aligns[i]) for i, cell in enumerate(header))]
    lines.append(sep.join("-" * width for width in widths))
    for row in body:
        lines.append(sep.join(_pad(cell, widths[i], aligns[i]) for i, cell in enumerate(row)))
    return "\n".join(lines)
