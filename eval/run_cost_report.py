"""LLM 成本 / 延迟 / 缓存报表。

数据源是 `llm_call_log`（每次模型调用一行）。报表回答三个问题：
1. 钱花在哪个场景、哪个模型上；
2. 延迟的 P50/P95 是多少，失败率多高；
3. 精确缓存到底省了多少调用。

用法：
    uv run python -m eval.run_cost_report --days 7
    uv run python -m eval.run_cost_report --days 1 --by-session
"""

from __future__ import annotations

import argparse
import statistics
from collections import defaultdict
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import select

from app.db.session import SessionLocal
from app.models import LlmCallLog
from eval.common import (
    RESULTS_DIR,
    render_console_table,
    render_markdown_table,
    timestamp,
    write_json,
    write_markdown,
)


def _percentile(values: list[int], ratio: float) -> int:
    if not values:
        return 0
    ordered = sorted(values)
    index = min(len(ordered) - 1, max(0, round((len(ordered) - 1) * ratio)))
    return int(ordered[index])


def _aggregate(rows: list[LlmCallLog]) -> list[dict[str, Any]]:
    buckets: dict[str, list[LlmCallLog]] = defaultdict(list)
    for row in rows:
        buckets[row.scene or "unknown"].append(row)

    result = []
    for scene, items in sorted(buckets.items(), key=lambda pair: -len(pair[1])):
        ok = [item for item in items if item.status == "ok"]
        cached = [item for item in items if item.status == "cache_hit"]
        errors = [item for item in items if item.status == "error"]
        latencies = [int(item.latency_ms or 0) for item in ok]
        total_cost = sum(float(item.cost_yuan or 0) for item in items)
        saved_cost = sum(float(item.cost_yuan or 0) for item in cached)
        result.append(
            {
                "scene": scene,
                "calls": len(items),
                "ok": len(ok),
                "cache_hit": len(cached),
                "error": len(errors),
                "cache_hit_rate": round(len(cached) / len(items), 3) if items else 0.0,
                "error_rate": round(len(errors) / len(items), 3) if items else 0.0,
                "prompt_tokens": sum(int(item.prompt_tokens or 0) for item in items),
                "completion_tokens": sum(int(item.completion_tokens or 0) for item in items),
                "cost_yuan": round(total_cost, 6),
                "latency_p50_ms": _percentile(latencies, 0.5),
                "latency_p95_ms": _percentile(latencies, 0.95),
                "latency_mean_ms": round(statistics.fmean(latencies), 1) if latencies else 0.0,
                "cached_cost_saved_yuan": round(saved_cost, 6),
            }
        )
    return result


def _by_session(rows: list[LlmCallLog]) -> list[dict[str, Any]]:
    buckets: dict[int, list[LlmCallLog]] = defaultdict(list)
    for row in rows:
        if row.session_id is not None:
            buckets[int(row.session_id)].append(row)

    result = []
    for session_id, items in sorted(buckets.items()):
        ok = [item for item in items if item.status == "ok"]
        latencies = [int(item.latency_ms or 0) for item in ok]
        result.append(
            {
                "session_id": session_id,
                "calls": len(items),
                "tokens": sum(
                    int(item.prompt_tokens or 0) + int(item.completion_tokens or 0) for item in items
                ),
                "cost_yuan": round(sum(float(item.cost_yuan or 0) for item in items), 6),
                "latency_p95_ms": _percentile(latencies, 0.95),
            }
        )
    return result


def _daily(rows: list[LlmCallLog]) -> list[dict[str, Any]]:
    buckets: dict[str, list[LlmCallLog]] = defaultdict(list)
    for row in rows:
        day = row.created_at.strftime("%Y-%m-%d") if row.created_at else "unknown"
        buckets[day].append(row)
    return [
        {
            "day": day,
            "calls": len(items),
            "cost_yuan": round(sum(float(item.cost_yuan or 0) for item in items), 6),
            "cache_hit_rate": round(
                sum(1 for item in items if item.status == "cache_hit") / len(items), 3
            )
            if items
            else 0.0,
        }
        for day, items in sorted(buckets.items())
    ]


def run(days: int) -> dict[str, Any]:
    since = datetime.now() - timedelta(days=days)
    db = SessionLocal()
    try:
        rows = list(
            db.scalars(
                select(LlmCallLog)
                .where(LlmCallLog.created_at >= since)
                .order_by(LlmCallLog.created_at)
            ).all()
        )
    finally:
        db.close()

    scenes = _aggregate(rows)
    total = {
        "calls": len(rows),
        "attributed_calls": sum(1 for item in rows if item.user_id is not None),
        "cost_yuan": round(sum(float(item.cost_yuan or 0) for item in rows), 6),
        "prompt_tokens": sum(int(item.prompt_tokens or 0) for item in rows),
        "completion_tokens": sum(int(item.completion_tokens or 0) for item in rows),
        "cache_hit_rate": round(
            sum(1 for item in rows if item.status == "cache_hit") / len(rows), 3
        )
        if rows
        else 0.0,
        "error_rate": round(sum(1 for item in rows if item.status == "error") / len(rows), 3)
        if rows
        else 0.0,
        "latency_p95_ms": _percentile(
            [int(item.latency_ms or 0) for item in rows if item.status == "ok"], 0.95
        ),
    }
    return {
        "generated_at": timestamp(),
        "window_days": days,
        "total": total,
        "scenes": scenes,
        "daily": _daily(rows),
        "sessions": _by_session(rows),
    }


def render(result: dict[str, Any]) -> str:
    total = result["total"]
    lines = [
        "# LLM 成本与延迟报表",
        "",
        f"- 生成时间：{result['generated_at']}",
        f"- 统计窗口：最近 {result['window_days']} 天",
        (
            f"- 总调用 {total['calls']} 次，成本 ¥{total['cost_yuan']:.4f}，"
            f"缓存命中率 {total['cache_hit_rate']:.1%}，错误率 {total['error_rate']:.1%}，"
            f"P95 延迟 {total['latency_p95_ms']}ms"
        ),
        *(
            [
                (
                    "> 本窗口内的调用都没有绑定用户（多为离线评估脚本产生），"
                    "因此没有「按会话」成本；生产链路的单场成本见 "
                    "`eval/results/e2e_interview.md`。"
                ),
                "",
            ]
            if total["attributed_calls"] == 0 and total["calls"]
            else []
        ),
        "## 按场景",
        "",
        render_markdown_table(
            ["场景", "调用", "ok", "缓存命中", "错误", "缓存率", "错误率", "输入 token", "输出 token", "成本(¥)", "P50(ms)", "P95(ms)"],
            [
                [
                    item["scene"],
                    item["calls"],
                    item["ok"],
                    item["cache_hit"],
                    item["error"],
                    f"{item['cache_hit_rate']:.1%}",
                    f"{item['error_rate']:.1%}",
                    item["prompt_tokens"],
                    item["completion_tokens"],
                    f"{item['cost_yuan']:.4f}",
                    item["latency_p50_ms"],
                    item["latency_p95_ms"],
                ]
                for item in result["scenes"]
            ],
            aligns=["l", "r", "r", "r", "r", "r", "r", "r", "r", "r", "r", "r"],
        ),
        "",
        "## 按天",
        "",
        render_markdown_table(
            ["日期", "调用", "成本(¥)", "缓存率"],
            [
                [item["day"], item["calls"], f"{item['cost_yuan']:.4f}", f"{item['cache_hit_rate']:.1%}"]
                for item in result["daily"]
            ],
            aligns=["l", "r", "r", "r"],
        ),
        "",
        "## 按会话（仅统计带 session_id 的调用）",
        "",
        render_markdown_table(
            ["会话", "调用", "tokens", "成本(¥)", "P95(ms)"],
            [
                [
                    item["session_id"],
                    item["calls"],
                    item["tokens"],
                    f"{item['cost_yuan']:.4f}",
                    item["latency_p95_ms"],
                ]
                for item in result["sessions"]
            ],
            aligns=["r", "r", "r", "r", "r"],
        ),
        "",
        "## 口径",
        "",
        (
            "1. 成本 = 输入 token / 1K × `LLM_PRICE_INPUT_PER_1K` + 输出 token / 1K × "
            "`LLM_PRICE_OUTPUT_PER_1K`，单价由 .env 按实际模型填写；换模型必须改单价，"
            "否则报表没有可比性。"
        ),
        "2. 缓存命中记 0 成本，但保留原调用的 token 数，便于估算「省了多少」。",
        "3. 失败调用也落库（成本按 0 计），错误率与失败耗时可查。",
        "4. 评估脚本的调用不绑定 session_id，因此只出现在全局场景统计里，不污染按场成本。",
        "",
    ]
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description="LLM 成本/延迟报表")
    parser.add_argument("--days", type=int, default=7)
    parser.add_argument("--no-write", action="store_true", help="只打印，不写 eval/results")
    args = parser.parse_args()

    result = run(max(1, args.days))
    if not args.no_write:
        write_json(RESULTS_DIR / "cost_report.json", result)
        write_markdown(RESULTS_DIR / "cost_report.md", render(result))

    print(
        render_console_table(
            ["场景", "调用", "缓存率", "错误率", "成本(元)", "P50", "P95"],
            [
                [
                    item["scene"],
                    item["calls"],
                    f"{item['cache_hit_rate']:.1%}",
                    f"{item['error_rate']:.1%}",
                    f"{item['cost_yuan']:.4f}",
                    item["latency_p50_ms"],
                    item["latency_p95_ms"],
                ]
                for item in result["scenes"]
            ],
            aligns=["l", "r", "r", "r", "r", "r", "r"],
        )
    )
    print(
        f"\n合计 {result['total']['calls']} 次，{result['total']['cost_yuan']:.4f} 元，"
        f"P95 {result['total']['latency_p95_ms']}ms"
    )


if __name__ == "__main__":
    main()
