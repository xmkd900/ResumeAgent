"""端到端跑一场真实面试，测"整场"的成本、延迟与行为。

与单测不同，这条链路是真的：建会话（读 JD + 生成开场）→ 逐轮判卷/决策/出题
→ 收尾评估，全程走 MySQL、Redis checkpoint 与真实模型。

它回答的是面试官最常追问的三个"上线问题"：
- 一场面试多少次模型调用、多少 token、多少钱；
- 单轮端到端延迟多少，P95 是多少；
- 模型决定问几题、追问多深，最终是否自然收尾。

用法：
    uv run python -m eval.run_e2e_interview --max-turns 8
"""

from __future__ import annotations

import argparse
import re
import statistics
import time
from datetime import datetime
from difflib import SequenceMatcher

from sqlalchemy import select

from app.core.config import settings
from app.core.security import hash_password
from app.db.session import SessionLocal
from app.models import InterviewSession, InterviewTurn, LlmCallLog, User
from app.observability.context import llm_scope
from app.services.interview import create_interview, finish_interview, submit_answer
from eval.common import (
    RESULTS_DIR,
    render_console_table,
    render_markdown_table,
    timestamp,
    write_json,
    write_markdown,
)

EVAL_USERNAME = "eval_bot"

JD = """后端开发工程师（AI 应用方向）
- 熟悉 MySQL 索引与事务，能定位慢查询；
- 熟悉 Redis 缓存与分布式锁，理解一致性与降级；
- 有消息队列使用经验，能处理重复消费与积压；
- 了解 RAG 检索链路，能说明召回与重排的取舍；
- 有线上故障排查经验，能讲清定位过程。"""

# 预置回答：覆盖强/中/弱与"不会"，让面试官有东西可追问，而不是每轮都换话题
ANSWERS = [
    (
        "我叫张三，做了三年后端，主要在做订单和支付这类交易系统。最近一年在带一个三人小组做"
        "订单中台，把原来散在三个服务里的下单逻辑收敛成一套，接了 6 条业务线。"
    ),
    (
        "订单中台里比较难的是支付回调和状态机。我们把订单状态收敛成 8 个状态，用状态机驱动，"
        "每次迁移都校验前置状态；支付回调做了幂等表，用 out_trade_no 做唯一键，重复回调直接返回成功。"
    ),
    (
        "压测是在预发环境做的，用 JMeter 压下单接口，200 并发持续 10 分钟，QPS 从 800 提到 3200，"
        "P99 从 420ms 降到 180ms。瓶颈主要在一张流水表的联合索引，少了最左列导致回表。"
    ),
    (
        "缓存这块我们用的是 Redis 集群，热点商品详情做了本地缓存 + Redis 两级，本地 200ms 过期。"
        "一致性上先更新数据库再删缓存，接受极短时间的不一致，因为商品详情不是强一致场景。"
    ),
    (
        "消息队列用的是 RocketMQ，消费端做了幂等：以业务单号 + 消息类型做唯一键，重复消息直接丢弃。"
        "积压的时候先看消费线程数和单条耗时，之前有一次是下游接口超时把线程池拖死了。"
    ),
    "分布式锁这块我没实际做过，只知道可以用 Redis 的 SETNX，具体怎么续期、锁误删怎么处理不太清楚。",
    (
        "RAG 我了解一点：文档先切分再 embedding 存向量库，查询时召回 topK 再重排。"
        "我们试过纯向量，口语化问题召回还行，但术语密集的问题不如 BM25，后来做成混合检索。"
    ),
    (
        "复盘的话，最大的教训是过早优化。订单中台一开始就上了分库分表，结果数据量根本没到，"
        "反而把事务和查询都搞复杂了，后来退回到单库 + 归档表。"
    ),
]


def _ensure_user(db) -> User:
    user = db.scalar(select(User).where(User.username == EVAL_USERNAME))
    if user is None:
        user = User(username=EVAL_USERNAME, password_hash=hash_password("eval1234"))
        db.add(user)
        db.commit()
        db.refresh(user)
    return user


def _norm_competency(text: str) -> str:
    return re.sub(r"[\s\-_/]+", "", (text or "")).lower()


def _match_required(required: list[str], covered: list[str]) -> list[str]:
    """能力项匹配：包含关系即算覆盖（"RAG" 与 "RAG 检索链路" 是同一项）。

    精确相等会把同义写法算成未覆盖，覆盖率会失真；这里给的是宽松上界，
    与 `run_interview_metrics.py` 的"精确匹配下界"互补。
    """
    normalized_covered = [item for item in (_norm_competency(name) for name in covered) if item]
    matched = []
    for name in required:
        target = _norm_competency(name)
        if not target:
            continue
        if any(target in item or item in target for item in normalized_covered):
            matched.append(name)
    return matched


def _percentile(values: list[float], ratio: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    index = min(len(ordered) - 1, max(0, round((len(ordered) - 1) * ratio)))
    return round(ordered[index], 2)


def _duplicate_rate(turns: list[InterviewTurn]) -> float:
    pairs = 0
    duplicates = 0
    for index in range(1, len(turns)):
        current = (turns[index].question or "")[:120]
        previous = (turns[index - 1].question or "")[:120]
        pairs += 1
        if SequenceMatcher(None, previous, current).ratio() >= 0.86:
            duplicates += 1
    return round(duplicates / pairs, 3) if pairs else 0.0


def run(max_turns: int) -> dict:
    db = SessionLocal()
    started = datetime.now()
    user = _ensure_user(db)
    user_id = user.id
    session_id: int | None = None
    turn_logs: list[dict] = []
    error: str | None = None
    create_seconds: float | None = None
    first_question = ""
    try:
        with llm_scope(user_id=user.id):
            detail = create_interview(
                db,
                user_id=user.id,
                position="后端开发工程师（评估）",
                resume_id=None,
                jd_text=JD,
                max_questions=max_turns,
            )
        session_id = detail.id
        first_question = detail.current_question.content if detail.current_question else ""
        create_seconds = round((datetime.now() - started).total_seconds(), 2)

        finished = False
        for index, answer in enumerate(ANSWERS[:max_turns], start=1):
            tick = time.perf_counter()
            with llm_scope(user_id=user.id, session_id=session_id):
                response = submit_answer(
                    db, user_id=user.id, session_id=session_id, answer=answer
                )
            elapsed = round(time.perf_counter() - tick, 2)
            turn_logs.append(
                {
                    "turn": index,
                    "latency_s": elapsed,
                    "score": response.judgement.score,
                    "verdict": response.judgement.verdict,
                    "degraded": response.degraded,
                    "next_question": response.next_question.content
                    if response.next_question
                    else None,
                    "finished": response.finished,
                }
            )
            if response.finished:
                finished = True
                break

        if not finished:
            with llm_scope(user_id=user.id, session_id=session_id):
                detail = finish_interview(db, user_id=user.id, session_id=session_id)
    except Exception as exc:  # noqa: BLE001 评估脚本要保留已完成的部分数据
        error = f"{type(exc).__name__}: {exc}"
        db.rollback()
    finally:
        db.close()

    db = SessionLocal()
    try:
        logs = list(
            db.scalars(
                select(LlmCallLog).where(
                    LlmCallLog.user_id == user_id,
                    LlmCallLog.created_at >= started,
                )
            ).all()
        )
        session = db.get(InterviewSession, session_id) if session_id else None
        turns = (
            list(
                db.scalars(
                    select(InterviewTurn)
                    .where(InterviewTurn.session_id == session_id)
                    .order_by(InterviewTurn.turn_index)
                ).all()
            )
            if session_id
            else []
        )
        covered = list((session.coverage or {}).get("competencies") or []) if session else []
        required = (
            [item.get("competency") for item in (session.briefing or {}).get("jd_requirements") or []]
            if session
            else []
        )
        required_clean = [item for item in required if item]
        matched = _match_required(required_clean, covered)
    finally:
        db.close()

    latencies = [item["latency_s"] for item in turn_logs]
    scores = [item["score"] for item in turn_logs]
    tokens = sum(int(item.prompt_tokens or 0) + int(item.completion_tokens or 0) for item in logs)
    metrics = {
        "generated_at": timestamp(),
        "user": EVAL_USERNAME,
        "session_id": session_id,
        "error": error,
        "create_seconds": create_seconds if session_id else None,
        "turns": len(turn_logs),
        "asked_count": session.asked_count if session else 0,
        "status": session.status if session else "unknown",
        "finished": bool(session and session.status == "finished"),
        "overall_score": session.overall_score if session else None,
        "latency": {
            "per_turn_p50_s": _percentile(latencies, 0.5),
            "per_turn_p95_s": _percentile(latencies, 0.95),
            "per_turn_max_s": round(max(latencies), 2) if latencies else 0.0,
            "mean_s": round(statistics.fmean(latencies), 2) if latencies else 0.0,
        },
        "cost": {
            "llm_calls": len(logs),
            "cache_hits": sum(1 for item in logs if item.status == "cache_hit"),
            "errors": sum(1 for item in logs if item.status == "error"),
            "tokens": tokens,
            "cost_yuan": round(sum(float(item.cost_yuan or 0) for item in logs), 6),
            "scenes": sorted({item.scene for item in logs}),
        },
        "behavior": {
            "avg_score": round(statistics.fmean(scores), 1) if scores else 0.0,
            "duplicate_question_rate": _duplicate_rate(turns),
            "covered_competencies": covered,
            "required_competencies": required_clean,
            "matched_competencies": matched,
            "coverage": round(len(matched) / max(1, len(required_clean)), 3)
            if required_clean
            else 0.0,
            "degraded_turns": sum(1 for item in turn_logs if item["degraded"]),
        },
        "turns_detail": turn_logs,
        "first_question": first_question if session_id else "",
    }
    return metrics


def render(result: dict) -> str:
    latency = result["latency"]
    cost = result["cost"]
    behavior = result["behavior"]
    lines = [
        "# 端到端面试实跑",
        "",
        f"- 生成时间：{result['generated_at']}",
        f"- 会话 ID：{result['session_id']}（评估账号 `{result['user']}`，跑完会清理；复跑会新建）",
        f"- 结果：{result['turns']} 轮，状态 `{result['status']}`，整场得分 {result['overall_score']}",
        f"- 建会话耗时：{result['create_seconds']}s（含读 JD、生成开场）",
    ]
    if result["error"]:
        lines.append(f"- **执行中断**：{result['error']}")
    lines += [
        "",
        "## 成本与延迟",
        "",
        render_markdown_table(
            ["指标", "数值"],
            [
                ["模型调用次数", cost["llm_calls"]],
                ["缓存命中", cost["cache_hits"]],
                ["失败调用", cost["errors"]],
                ["总 token", cost["tokens"]],
                ["整场成本(¥)", f"{cost['cost_yuan']:.4f}"],
                ["单轮 P50 / P95", f"{latency['per_turn_p50_s']}s / {latency['per_turn_p95_s']}s"],
                ["单轮最慢", f"{latency['per_turn_max_s']}s"],
                ["平均单轮成本(¥)", f"{cost['cost_yuan'] / max(1, result['turns']):.4f}"],
            ],
            aligns=["l", "r"],
        ),
        "",
        "## 行为",
        "",
        render_markdown_table(
            ["指标", "数值"],
            [
                ["实际题数 / 预算", f"{result['turns']} / {result['asked_count'] or '-'}"],
                ["平均判卷分", behavior["avg_score"]],
                ["相邻题重复率", f"{behavior['duplicate_question_rate']:.1%}"],
                ["能力覆盖率", f"{behavior['coverage']:.1%}（{len(behavior['matched_competencies'])}/{len(behavior['required_competencies'])}）"],
                ["降级轮次", behavior["degraded_turns"]],
                ["覆盖能力项", "、".join(behavior["covered_competencies"]) or "-"],
            ],
            aligns=["l", "r"],
        ),
        "",
        "## 逐轮",
        "",
        render_markdown_table(
            ["轮", "耗时(s)", "判卷", "verdict", "下一题"],
            [
                [
                    item["turn"],
                    item["latency_s"],
                    item["score"],
                    item["verdict"],
                    (item["next_question"] or "-")[:80],
                ]
                for item in result["turns_detail"]
            ],
            aligns=["r", "r", "r", "l", "l"],
        ),
        "",
        (
            "> 说明：本场使用脚本预置回答，问题由面试官动态生成，二者主题未必对齐，"
            "因此判分偏低、覆盖率只作链路验证；成本口径见 `eval/run_cost_report.py` 的单价配置。"
            "覆盖率按能力项包含关系匹配（宽松上界），"
            "`run_interview_metrics.py` 的精确匹配是下界。"
        ),
        "",
    ]
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description="端到端面试实跑")
    parser.add_argument("--max-turns", type=int, default=8)
    args = parser.parse_args()

    cache_was_enabled = settings.LLM_CACHE_ENABLED
    # 端到端要测真实成本与延迟，缓存命中会把它压成 0；必须关掉
    settings.LLM_CACHE_ENABLED = False
    try:
        result = run(max(2, args.max_turns))
    finally:
        settings.LLM_CACHE_ENABLED = cache_was_enabled
    write_json(RESULTS_DIR / "e2e_interview.json", result)
    write_markdown(RESULTS_DIR / "e2e_interview.md", render(result))

    print(
        render_console_table(
            ["指标", "数值"],
            [
                ["轮数", result["turns"]],
                ["状态", result["status"]],
                ["整场得分", result["overall_score"]],
                ["调用次数", result["cost"]["llm_calls"]],
                ["整场成本(元)", f"{result['cost']['cost_yuan']:.4f}"],
                ["单轮 P95(s)", result["latency"]["per_turn_p95_s"]],
                ["覆盖率", f"{result['behavior']['coverage']:.1%}"],
            ],
            aligns=["l", "r"],
        )
    )
    if result["error"]:
        print(f"\n执行中断：{result['error']}")


if __name__ == "__main__":
    main()
