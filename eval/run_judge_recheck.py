"""用当前代码重判历史回答，得到"当前版本"的真实一致率。

为什么必须重判
--------------
盲标那 30 条回答的分数是历史记录，其中 26 条产自旧版判卷
（judgement 里没有 `point_results`，那是 v1.10 之前的结构）。
把它们和人工标签比对，测到的是**旧版本**的一致性，不能代表当前代码。

本脚本把同一批回答用当前 judge 重新判一次，再做三件事：
1. 当前版本 vs 人工标签的一致率（这才是对外该引用的数字）；
2. 旧分数 vs 新分数的漂移（说明两版差异有多大）；
3. 逐条对比，指出哪些是"版本变了才改判"的。

用法：
    uv run python -m eval.run_judge_recheck
    uv run python -m eval.run_judge_recheck --repeats 2
"""

from __future__ import annotations

import argparse
import csv
import io
import statistics
import time
from collections import Counter
from pathlib import Path
from typing import Any

from sqlalchemy import select

from app.core.config import settings
from app.db.session import SessionLocal
from app.models import InterviewSession, InterviewTurn
from app.services.interview_judge import judge_answer
from eval.common import (
    RESULTS_DIR,
    render_console_table,
    render_markdown_table,
    timestamp,
    write_json,
    write_markdown,
)

LABELS_FILE = Path(__file__).resolve().parent / "data" / "judge_labels_blind.csv"
LABELS = ("good", "partial", "bad")


def _read_csv(path: Path) -> list[dict[str, str]]:
    """读标注 CSV，兼容 UTF-8/BOM 与 GBK/GB18030。

    人工标注用 Excel/WPS 保存，中文列默认落成 GBK，硬编码 utf-8-sig 会
    在第一个中文字符处抛 UnicodeDecodeError。
    """
    raw = path.read_bytes()
    for encoding in ("utf-8-sig", "gb18030"):
        try:
            return list(csv.DictReader(io.StringIO(raw.decode(encoding))))
        except UnicodeDecodeError:
            continue
    raise ValueError(f"无法识别标注文件编码：{path}")


def _kappa(pairs: list[tuple[str, str]]) -> float:
    total = len(pairs)
    if not total:
        return 0.0
    observed = sum(1 for a, b in pairs if a == b) / total
    human = Counter(a for a, _ in pairs)
    judge = Counter(b for _, b in pairs)
    expected = sum(human[label] / total * judge[label] / total for label in LABELS)
    return 1.0 if expected >= 1 else (observed - expected) / (1 - expected)


def _load_labels() -> dict[int, str]:
    rows = _read_csv(LABELS_FILE)
    return {
        int(row["turn_id"]): (row.get("label") or "").strip().lower()
        for row in rows
        if (row.get("label") or "").strip().lower() in LABELS
    }


def run(repeats: int) -> dict[str, Any]:
    labels = _load_labels()
    db = SessionLocal()
    try:
        rows = db.execute(
            select(InterviewTurn, InterviewSession)
            .join(InterviewSession, InterviewTurn.session_id == InterviewSession.id)
            .where(InterviewTurn.id.in_(list(labels)))
        ).all()
        items = []
        for turn, session in rows:
            judgement_store = turn.judgement or {}
            items.append(
                {
                    "turn_id": turn.id,
                    "session_id": session.id,
                    "human": labels[turn.id],
                    "old_score": turn.score,
                    "old_verdict": (turn.verdict or "").strip().lower(),
                    "old_has_points": bool(judgement_store.get("point_results")),
                    "question": turn.question or "",
                    "expected_points": list(turn.expected_points or []),
                    "rubric": dict(turn.rubric or {}),
                    "answer": turn.answer or "",
                    "position": session.position,
                    "depth": turn.depth or 0,
                }
            )
    finally:
        db.close()

    for item in items:
        runs = []
        failures = 0
        # 模型偶发返回非法 JSON、或触发上游限流：单条失败不该让整场评估作废。
        # 之前只补判 3 次，连发 60 次调用时会撞上限流，导致 3 条样本被静默丢掉、
        # 一致率从 86.7% 虚降到 70.4%。这里改为带退避的 6 次重试。
        while len(runs) < max(1, repeats) and failures < 6:
            try:
                judgement = judge_answer(
                    question=item["question"],
                    expected_points=item["expected_points"],
                    rubric=item["rubric"],
                    answer=item["answer"],
                    position=item["position"],
                    history=[],
                    depth=item["depth"],
                )
            except Exception:  # noqa: BLE001 评估脚本要能跳过坏样本继续跑
                failures += 1
                # 指数退避：限流是瞬时的，连着重试只会继续失败
                time.sleep(min(2**failures, 20))
                continue
            points = judgement.point_results or []
            covered = sum(1 for row in points if row.get("status") == "covered")
            partial = sum(1 for row in points if row.get("status") == "partial")
            total = len(points) or 1
            runs.append(
                {
                    "score": judgement.score,
                    "verdict": judgement.verdict,
                    "coverage_ratio": round((covered + 0.5 * partial) / total, 3),
                    "capped_by": judgement.capped_by or "",
                    # 保留逐要点判定：事后核查「人标 partial、模型判 covered」这类
                    # 分歧时，必须能看到模型到底认为哪条要点答到了、依据是什么。
                    "points": [
                        {
                            "id": row.get("id"),
                            "status": row.get("status"),
                            "note": (row.get("note") or "")[:80],
                        }
                        for row in points
                    ],
                }
            )
        item["judge_failures"] = failures
        if not runs:
            item["runs"] = []
            item["new_score"] = None
            item["new_verdict"] = ""
            item["new_coverage"] = None
            continue
        item["runs"] = runs
        item["new_score"] = round(statistics.fmean([run["score"] for run in runs]), 2)
        item["new_verdict"] = Counter(run["verdict"] for run in runs).most_common(1)[0][0]
        item["new_coverage"] = runs[0]["coverage_ratio"]

    def _agreement(key: str) -> dict[str, Any]:
        pairs = [(item["human"], item[key]) for item in items if item.get(key)]
        hits = sum(1 for human, judge in pairs if human == judge)
        return {
            "n": len(pairs),
            "hits": hits,
            "rate": round(hits / len(pairs), 3) if pairs else 0.0,
            "kappa": round(_kappa(pairs), 3) if pairs else 0.0,
            "confusion": {
                f"{level}->{actual}": count
                for (level, actual), count in sorted(
                    Counter((item["human"], item[key]) for item in items if item.get(key)).items()
                )
            },
        }

    old_subset = [item for item in items if not item["old_has_points"]]
    new_subset = [item for item in items if item["old_has_points"]]

    drifts = [
        item["new_score"] - float(item["old_score"])
        for item in items
        if item["old_score"] is not None and item["new_score"] is not None
    ]
    changed = sum(
        1 for item in items if item["old_verdict"] and item["old_verdict"] != item["new_verdict"]
    )

    return {
        "generated_at": timestamp(),
        "config": {"repeats": max(1, repeats), "labels": LABELS_FILE.name},
        "composition": {
            "total": len(items),
            "old_version": len(old_subset),
            "current_version": len(new_subset),
        },
        "agreement": {
            "current_vs_human": _agreement("new_verdict"),
            "old_vs_human": _agreement("old_verdict"),
        },
        "drift": {
            "mean": round(statistics.fmean(drifts), 2) if drifts else 0.0,
            "min": round(min(drifts), 2) if drifts else 0.0,
            "max": round(max(drifts), 2) if drifts else 0.0,
            "verdict_changed": changed,
        },
        "items": items,
    }


def render(result: dict[str, Any]) -> str:
    comp = result["composition"]
    current = result["agreement"]["current_vs_human"]
    old = result["agreement"]["old_vs_human"]
    drift = result["drift"]
    lines = [
        "# 当前版本重判历史回答",
        "",
        f"- 生成时间：{result['generated_at']}",
        f"- 样本：{comp['total']} 条带人工标签的真实回答，每条判 {result['config']['repeats']} 次",
        (
            f"- **样本构成**：库里的历史分数中，{comp['old_version']} 条产自旧版判卷"
            f"（judgement 无 `point_results`），{comp['current_version']} 条产自当前版本"
        ),
        "",
        "## 一致率对照",
        "",
        render_markdown_table(
            ["口径", "N", "一致率", "kappa", "说明"],
            [
                [
                    "**当前版本重判**",
                    current["n"],
                    f"**{current['rate']:.1%}**",
                    current["kappa"],
                    "用现在的代码重新判，应对外引用这个数",
                ],
                [
                    "库里历史分数",
                    old["n"],
                    f"{old['rate']:.1%}",
                    old["kappa"],
                    "旧分数混了历史版本，不能代表当前能力",
                ],
            ],
            aligns=["l", "r", "r", "r", "l"],
        ),
        "",
        "> 之前报告的 73.3% 是「历史分数 vs 人工标签」，其中七成样本已被新版取代。",
        "> 上表第一行才是当前代码的真实水平。",
        "",
        "## 新旧版本漂移",
        "",
        render_markdown_table(
            ["指标", "数值"],
            [
                ["分数平均变化", f"{drift['mean']:+.2f}"],
                ["变化范围", f"{drift['min']:+.1f} ~ {drift['max']:+.1f}"],
                ["档位被改判的条数", f"{drift['verdict_changed']}/{comp['total']}"],
            ],
            aligns=["l", "r"],
        ),
        "",
        "## 当前版本混淆矩阵",
        "",
        render_markdown_table(
            ["人工 \\ 模型", "good", "partial", "bad"],
            [
                [
                    human,
                    current["confusion"].get(f"{human}->good", 0),
                    current["confusion"].get(f"{human}->partial", 0),
                    current["confusion"].get(f"{human}->bad", 0),
                ]
                for human in LABELS
            ],
            aligns=["l", "r", "r", "r"],
        ),
        "",
        "## 逐条对比",
        "",
        render_markdown_table(
            ["turn", "人工", "旧分", "旧档", "旧版?", "新分", "新档", "覆盖", "判定"],
            [
                [
                    item["turn_id"],
                    item["human"],
                    item["old_score"] if item["old_score"] is not None else "-",
                    item["old_verdict"] or "-",
                    "旧" if not item["old_has_points"] else "新",
                    item["new_score"] if item["new_score"] is not None else "判卷失败",
                    item["new_verdict"] or "-",
                    f"{item['new_coverage']:.2f}" if item["new_coverage"] is not None else "-",
                    "一致" if item["new_verdict"] == item["human"] else "**不一致**",
                ]
                for item in sorted(result["items"], key=lambda x: x["turn_id"])
            ],
            aligns=["r", "l", "r", "l", "l", "r", "l", "r", "l"],
        ),
        "",
        "## 口径",
        "",
        (
            "1. **为什么要重判**：判卷逻辑改过多次（ADR-004 → ADR-006），"
            "库里的分数是各版本累积的结果；直接拿历史分数比人工标签，"
            "测到的是「历史平均表现」，不是「现在的代码」。"
        ),
        (
            "2. **重判用的就是生产代码路径**：同一个 `judge_answer`、同一套要点与 rubric，"
            "只是把温度 0 的输出重复采样若干次取多数。"
        ),
        ("3. 人工标签来自盲标（标注时看不到模型结论），因此可以用于评判当前版本。"),
        (
            "4. 样本 30 条，置信区间仍宽；本表用于纠正「用旧分数当当前水平」的问题，"
            "不做小数点级推断。"
        ),
        "",
    ]
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description="当前版本重判历史回答")
    parser.add_argument("--repeats", type=int, default=2)
    args = parser.parse_args()

    cache_was_enabled = settings.LLM_CACHE_ENABLED
    settings.LLM_CACHE_ENABLED = False
    try:
        result = run(args.repeats)
    finally:
        settings.LLM_CACHE_ENABLED = cache_was_enabled

    write_json(RESULTS_DIR / "judge_recheck.json", result)
    write_markdown(RESULTS_DIR / "judge_recheck.md", render(result))

    current = result["agreement"]["current_vs_human"]
    old = result["agreement"]["old_vs_human"]
    print(
        render_console_table(
            ["口径", "N", "一致率", "kappa"],
            [
                ["当前版本重判", current["n"], f"{current['rate']:.1%}", current["kappa"]],
                ["库里历史分数", old["n"], f"{old['rate']:.1%}", old["kappa"]],
            ],
            aligns=["l", "r", "r", "r"],
        )
    )
    comp = result["composition"]
    print(f"\n样本构成：旧版 {comp['old_version']} 条 / 当前版 {comp['current_version']} 条")
    print(f"档位被改判：{result['drift']['verdict_changed']}/{comp['total']}")


if __name__ == "__main__":
    main()
