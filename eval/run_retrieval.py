"""题库检索离线评估：5 种配置 × 3 组查询，全部走真实 MySQL / Qdrant。

用法：
    uv run python -m eval.run_retrieval

产物：
    eval/results/retrieval.json  原始逐条结果 + 汇总
    eval/results/retrieval.md    中文表格与口径说明
"""

from __future__ import annotations

import json
import os
import statistics
import sys
import time
from collections import Counter
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy.orm import Session

from app.core.config import settings
from app.db.session import SessionLocal
from app.models import InterviewQuestion
from app.services import embedding, vector_store
from app.services.interview_context import (
    MIN_QUERY_COVERAGE,
    _filter_relevance,
    load_question_pool,
    rank_by_bm25f,
    search_bank_outcome,
)
from eval.common import (
    DEFAULT_DATASET,
    RESULTS_DIR,
    load_cases,
    render_console_table,
    render_markdown_table,
    timestamp,
    write_json,
    write_markdown,
)

TOP_K = 5
RRF_K = 60
# RRF 两路各取多深：固定 20，避免用 5 条互相融合导致向量仅能改写 Top5
RRF_DEPTH = 20
GROUPS = ("gold", "colloquial", "noise")
CONFIG_ORDER = ("bm25", "vector", "rrf", "prod_bm25", "prod_vector")
DOMAINS = ("backend", "frontend", "agent", "common")

CONFIG_META: dict[str, dict[str, Any]] = {
    "bm25": {
        "label": "BM25F",
        "description": "rank_by_bm25f + _filter_relevance，取前 5",
        "params": {"min_coverage": MIN_QUERY_COVERAGE, "field_weights": "默认 FIELD_WEIGHTS"},
    },
    "vector": {
        "label": "纯向量",
        "description": "search_question_ids(min_score=0.0)，按 id 回表，不做 competency/difficulty 过滤",
        "params": {"limit": TOP_K, "min_score": 0.0},
    },
    "rrf": {
        "label": "RRF 等权",
        "description": f"BM25 排序与向量排序各取前 {RRF_DEPTH}，k={RRF_K} 等权融合，取前 5",
        "params": {"k": RRF_K, "depth": RRF_DEPTH},
    },
    "prod_bm25": {
        "label": "生产·向量关",
        "description": "search_bank_outcome，临时 ENABLE_VECTOR_SEARCH=False",
        "params": {"limit": TOP_K, "enable_vector_search": False},
    },
    "prod_vector": {
        "label": "生产·向量开",
        "description": "search_bank_outcome，临时 ENABLE_VECTOR_SEARCH=True（向量仅补位）",
        "params": {"limit": TOP_K, "enable_vector_search": True},
    },
}

# 向量链路探针：证明 embedding 与 Qdrant 真的被调用，而不是空跑
_STATS: dict[str, int] = {
    "embed_calls": 0,
    "embed_ok": 0,
    "embed_failures": 0,
    "embed_cache_hits": 0,
    "embed_disk_hits": 0,
    "vector_searches": 0,
    "vector_hits": 0,
}
_EMBED_ERRORS: list[str] = []

_ORIG_EMBED_QUERY = embedding.embed_query
_ORIG_SEARCH_IDS = vector_store.search_question_ids


def _reset_stats() -> None:
    for key in _STATS:
        _STATS[key] = 0
    _EMBED_ERRORS.clear()


def _snapshot_stats() -> dict[str, Any]:
    snapshot: dict[str, Any] = dict(_STATS)
    snapshot["embedding_errors"] = list(_EMBED_ERRORS)
    return snapshot


def _install_probes() -> None:
    """给向量链路装计数器（不改业务逻辑，只统计调用与失败）。

    三个保护（2026-12-05 加，都是踩过坑才加的）：

    1. **同查询缓存**：`vector` / `rrf` / `prod_vector` 三个配置会对同一批
       93 条查询各 embed 一次，共 279 次。进程内缓存后降到 93 次。
    2. **磁盘持久化**：云端 embedding 按 RPM 计费，实测 0.12s 与 0.6s 间隔
       都会触发 429（配额与其它使用者共享）。缓存到 `eval/results/embedding_cache.json`
       后，每个查询只真正 embed 一次，重跑时直接读本地。
       该文件是可再生的派生数据，已加入 `.gitignore`。
    3. **节流**：即使有缓存，首次填充仍要限速；内置重试只有 3 次，
       打满配额会让整轮评估中断。
    """
    cache: dict[tuple[str, str], list[float]] = {}
    # 云端 embedding 按 RPM 计费配额，且内置重试只有 3 次。
    # 实测 0.12s（≈500 RPM）与 0.6s（≈100 RPM）都会触发 429，
    # 说明配额比预期紧、且与其它使用者共享。因此改为**磁盘持久化缓存**：
    # 每个查询只真正 embed 一次，之后无论重跑多少次都直接读本地。
    # 这既解决了限流，也让评估可复现（同一条查询的向量永远一致）。
    min_interval = float(os.getenv("EVAL_EMBED_MIN_INTERVAL", "0.6"))
    last_call = [0.0]
    disk_cache_path = RESULTS_DIR / "embedding_cache.json"
    disk: dict[str, list[float]] = {}
    if disk_cache_path.exists():
        try:
            disk = json.loads(disk_cache_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            disk = {}
    dirty = [False]

    def _flush() -> None:
        if dirty[0]:
            disk_cache_path.write_text(
                json.dumps(disk, ensure_ascii=False), encoding="utf-8"
            )
            dirty[0] = False

    def embed_query(text: str, **kwargs: Any) -> list[float]:
        key = (text, str(kwargs.get("model") or ""))
        if key in cache:
            _STATS["embed_cache_hits"] += 1
            return cache[key]
        if text in disk:
            _STATS["embed_disk_hits"] += 1
            cache[key] = disk[text]
            return disk[text]

        _STATS["embed_calls"] += 1
        wait = min_interval - (time.monotonic() - last_call[0])
        if wait > 0:
            time.sleep(wait)
        try:
            vector = _ORIG_EMBED_QUERY(text, **kwargs)
        except Exception as exc:
            _STATS["embed_failures"] += 1
            _EMBED_ERRORS.append(f"{type(exc).__name__}: {exc}")
            _flush()
            raise
        finally:
            last_call[0] = time.monotonic()
        _STATS["embed_ok"] += 1
        cache[key] = vector
        disk[text] = vector
        dirty[0] = True
        # 每 10 条落一次盘，中途失败也不用从头再来
        if _STATS["embed_ok"] % 10 == 0:
            _flush()
        return vector

    def search_question_ids(query: str, **kwargs: Any) -> list[tuple[int, float]]:
        _STATS["vector_searches"] += 1
        try:
            hits = _ORIG_SEARCH_IDS(query, **kwargs)
        finally:
            _flush()
        _STATS["vector_hits"] += len(hits)
        return hits

    embedding.embed_query = embed_query
    vector_store.search_question_ids = search_question_ids


@dataclass(slots=True)
class CaseResult:
    """单条查询在某个配置下的结果。"""

    kind: str
    domain: str
    query: str
    gold: list[str]
    cap: int
    returned: list[dict[str, Any]]
    hits: int
    hit_at_1: bool
    reciprocal_rank: float
    extra: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "domain": self.domain,
            "query": self.query,
            "gold_competencies": self.gold,
            "cap": self.cap,
            "returned": self.returned,
            "hits": self.hits,
            "normalized_recall": round(self.hits / self.cap, 4) if self.cap else None,
            "hit_at_1": self.hit_at_1,
            "reciprocal_rank": round(self.reciprocal_rank, 4),
            "extra": self.extra,
        }


def _mean(values: list[float]) -> float:
    return round(statistics.fmean(values), 4) if values else 0.0


def _by_ids(
    db: Session, question_ids: list[int], pool: list[InterviewQuestion]
) -> list[InterviewQuestion]:
    """按检索返回的 id 回表；优先命中当前候选池，缺失再查 MySQL。"""
    index = {question.id: question for question in pool}
    questions: list[InterviewQuestion] = []
    for question_id in question_ids:
        question = index.get(question_id)
        if question is None:
            question = db.get(InterviewQuestion, question_id)
        if question is not None:
            questions.append(question)
    return questions


def _cap(pool: list[InterviewQuestion], gold: list[str]) -> int:
    """该查询的召回上限：题库里属于金标能力项（competency）的题数，最多 5。"""
    gold_set = set(gold)
    return min(TOP_K, sum(1 for question in pool if question.competency in gold_set))


def _build_case_result(
    case: dict[str, Any],
    cap: int,
    questions: list[InterviewQuestion],
    scores: dict[int, float],
    extra: dict[str, Any],
) -> CaseResult:
    gold = set(case["gold_competencies"])
    returned: list[dict[str, Any]] = []
    for rank, question in enumerate(questions[:TOP_K], 1):
        item: dict[str, Any] = {
            "rank": rank,
            "id": question.id,
            "competency": question.competency,
        }
        score = scores.get(question.id)
        if score is not None:
            item["score"] = round(float(score), 6)
        returned.append(item)

    hits = sum(1 for item in returned if item["competency"] in gold)
    first_rank = next((item["rank"] for item in returned if item["competency"] in gold), 0)
    return CaseResult(
        kind=case["kind"],
        domain=case["domain"],
        query=case["query"],
        gold=list(case["gold_competencies"]),
        cap=cap,
        returned=returned,
        hits=hits,
        hit_at_1=bool(returned) and returned[0]["competency"] in gold,
        reciprocal_rank=1.0 / first_rank if first_rank else 0.0,
        extra=extra,
    )


def _retrieve_bm25(
    pool: list[InterviewQuestion], query: str
) -> tuple[list[InterviewQuestion], dict[int, float], dict[str, Any]]:
    scores, coverage = rank_by_bm25f(pool, query)
    kept, top_score, dropped = _filter_relevance(pool, scores, coverage)
    return kept[:TOP_K], scores, {"top_score": round(top_score, 6), "filtered_out": dropped}


def _retrieve_vector(
    db: Session, case: dict[str, Any], pool: list[InterviewQuestion]
) -> tuple[list[InterviewQuestion], dict[int, float], dict[str, Any]]:
    hits = vector_store.search_question_ids(
        case["query"], domain=case["domain"], limit=TOP_K, min_score=0.0
    )
    score_by_id = dict(hits)
    questions = _by_ids(db, [question_id for question_id, _ in hits], pool)
    return questions, score_by_id, {"min_score": 0.0, "candidates": len(hits)}


def _retrieve_rrf(
    db: Session, case: dict[str, Any], pool: list[InterviewQuestion]
) -> tuple[list[InterviewQuestion], dict[int, float], dict[str, Any]]:
    """等权 RRF：BM25F 排序（覆盖率过滤前）与向量排序各取前 RRF_DEPTH。"""
    bm25_scores, _ = rank_by_bm25f(pool, case["query"])
    bm25_ids = [question.id for question in pool if bm25_scores.get(question.id, 0.0) > 0]
    bm25_ids.sort(key=lambda question_id: (-bm25_scores[question_id], question_id))
    bm25_ids = bm25_ids[:RRF_DEPTH]

    vector_hits = vector_store.search_question_ids(
        case["query"], domain=case["domain"], limit=RRF_DEPTH, min_score=0.0
    )
    vector_ids = [question_id for question_id, _ in vector_hits]

    fused: dict[int, float] = {}
    for rank, question_id in enumerate(bm25_ids, 1):
        fused[question_id] = fused.get(question_id, 0.0) + 1.0 / (RRF_K + rank)
    for rank, question_id in enumerate(vector_ids, 1):
        fused[question_id] = fused.get(question_id, 0.0) + 1.0 / (RRF_K + rank)

    ordered = sorted(fused.items(), key=lambda item: (-item[1], item[0]))[:TOP_K]
    questions = _by_ids(db, [question_id for question_id, _ in ordered], pool)
    extra = {
        "rrf_k": RRF_K,
        "depth": RRF_DEPTH,
        "bm25_candidates": len(bm25_ids),
        "vector_candidates": len(vector_ids),
    }
    return questions, dict(ordered), extra


def _retrieve_prod(
    db: Session, case: dict[str, Any], enabled: bool
) -> tuple[list[InterviewQuestion], dict[int, float], dict[str, Any]]:
    settings.ENABLE_VECTOR_SEARCH = enabled
    outcome = search_bank_outcome(db, domain=case["domain"], query=case["query"], limit=TOP_K)
    extra = {
        "degraded": outcome.degraded,
        "vector_used": outcome.vector_used,
        "filtered_out": outcome.filtered_out,
        "reasons": list(outcome.reasons),
    }
    return outcome.questions, {}, extra


def _summarize(results: list[CaseResult]) -> dict[str, Any]:
    n = len(results)
    if not results:
        return {"n": 0}
    if results[0].kind == "noise":
        return {
            "n": n,
            "top1_hits": sum(1 for result in results if result.returned),
            "returned": sum(len(result.returned) for result in results),
        }
    evaluable = [result for result in results if result.cap > 0]
    return {
        "n": n,
        "n_evaluable": len(evaluable),
        "recall@5": _mean([result.hits / result.cap for result in evaluable]),
        "avg_relevant": _mean([float(result.hits) for result in results]),
        "hit@1": _mean([1.0 if result.hit_at_1 else 0.0 for result in results]),
        "mrr@5": _mean([result.reciprocal_rank for result in results]),
    }


def _run_config(
    db: Session,
    name: str,
    cases: list[dict[str, Any]],
    pools: dict[str, list[InterviewQuestion]],
    caps: dict[tuple[str, str], int],
) -> dict[str, Any]:
    meta = CONFIG_META[name]
    _reset_stats()
    results: list[CaseResult] = []
    for case in cases:
        pool = pools[case["domain"]]
        scores: dict[int, float] = {}
        extra: dict[str, Any] = {}
        if name == "bm25":
            questions, scores, extra = _retrieve_bm25(pool, case["query"])
        elif name == "vector":
            questions, scores, extra = _retrieve_vector(db, case, pool)
        elif name == "rrf":
            questions, scores, extra = _retrieve_rrf(db, case, pool)
        else:
            questions, scores, extra = _retrieve_prod(db, case, name == "prod_vector")
        result = _build_case_result(
            case, caps[(case["domain"], case["query"])], questions, scores, extra
        )
        results.append(result)

    stats = _snapshot_stats()
    stats["vector_used"] = sum(1 for result in results if result.extra.get("vector_used"))
    groups = {
        kind: _summarize([result for result in results if result.kind == kind]) for kind in GROUPS
    }
    return {
        "label": meta["label"],
        "description": meta["description"],
        "params": meta["params"],
        "stats": stats,
        "groups": groups,
        "cases": [result.to_dict() for result in results],
    }


def _consistency(configs: dict[str, Any]) -> dict[str, Any]:
    """bm25 与 prod_bm25 应逐条一致，否则说明生产路径还有额外逻辑。"""
    bm25 = {case["query"]: case for case in configs["bm25"]["cases"]}
    prod = {case["query"]: case for case in configs["prod_bm25"]["cases"]}
    mismatches: list[dict[str, Any]] = []
    for query, case in bm25.items():
        prod_case = prod.get(query)
        ids = [item["id"] for item in case["returned"]]
        prod_ids = [item["id"] for item in prod_case["returned"]] if prod_case else None
        if ids != prod_ids:
            mismatches.append({"query": query, "bm25": ids, "prod_bm25": prod_ids})
    return {"bm25_equals_prod_bm25": not mismatches, "mismatches": mismatches}


def _fmt(value: Any, digits: int = 3) -> str:
    if value is None:
        return "-"
    if isinstance(value, float):
        return f"{value:.{digits}f}"
    return str(value)


def _build_markdown(report: dict[str, Any]) -> str:
    environment = report["environment"]
    dataset = report["dataset"]
    configs = report["configs"]
    params = report["params"]
    counts = dataset["counts"]

    metric_headers = [
        "配置",
        "金标 Recall@5",
        "金标 平均相关",
        "金标 Hit@1",
        "金标 MRR@5",
        "口语 Recall@5",
        "口语 平均相关",
        "口语 Hit@1",
        "口语 MRR@5",
        "noise Top1",
        "noise 返回",
    ]
    metric_rows = []
    for name in CONFIG_ORDER:
        config = configs[name]
        gold = config["groups"]["gold"]
        colloq = config["groups"]["colloquial"]
        noise = config["groups"]["noise"]
        metric_rows.append(
            [
                f"`{name}`（{config['label']}）",
                _fmt(gold.get("recall@5")),
                _fmt(gold.get("avg_relevant"), 2),
                _fmt(gold.get("hit@1")),
                _fmt(gold.get("mrr@5")),
                _fmt(colloq.get("recall@5")),
                _fmt(colloq.get("avg_relevant"), 2),
                _fmt(colloq.get("hit@1")),
                _fmt(colloq.get("mrr@5")),
                noise.get("top1_hits", 0),
                noise.get("returned", 0),
            ]
        )

    stats_headers = [
        "配置",
        "embed_query 调用",
        "成功",
        "失败",
        "search_question_ids 调用",
        "向量候选数",
        "向量补位触发",
    ]
    stats_rows = []
    for name in CONFIG_ORDER:
        stats = configs[name]["stats"]
        stats_rows.append(
            [
                f"`{name}`",
                stats["embed_calls"],
                stats["embed_ok"],
                stats["embed_failures"],
                stats["vector_searches"],
                stats["vector_hits"],
                stats["vector_used"],
            ]
        )

    n_rows = [
        ["gold", counts.get("gold", 0), "competency ∈ gold_competencies"],
        ["colloquial", counts.get("colloquial", 0), "competency ∈ gold_competencies"],
        ["noise", counts.get("noise", 0), "无金标；看是否仍返回 Top1（越少越好）"],
    ]

    bm25_recall = configs["prod_bm25"]["groups"]["gold"].get("recall@5")
    rrf_recall = configs["rrf"]["groups"]["gold"].get("recall@5")
    stale = "（索引与题库数量不一致，可能未重建）" if environment["index_stale"] else ""

    lines = [
        "# 题库检索离线评估",
        "",
        f"- 生成时间：{report['generated_at']}",
        f"- 金标集：`{dataset['path']}`，共 {dataset['total']} 条",
        (
            f"- 题库：{environment['question_total']} 道已发布题；"
            f"Qdrant `{environment['qdrant_collection']}` 索引 "
            f"{environment['index_count']} 条{stale}"
        ),
        f"- embedding：`{environment['embedding']}`",
        (
            f"- 关键参数：TOP_K={params['top_k']}，RRF k={params['rrf_k']}"
            f"（两路各取前 {params['rrf_depth']}），"
            f"MIN_QUERY_COVERAGE={environment['min_query_coverage']}，"
            f"VECTOR_MIN_SCORE={environment['vector_min_score']}"
        ),
        (
            f"- `ENABLE_VECTOR_SEARCH` 运行前原值："
            f"`{environment['enable_vector_search_original']}`（评估结束后已恢复）"
        ),
        "",
        "## 主结果",
        "",
        render_markdown_table(
            metric_headers,
            metric_rows,
            aligns=["l", "r", "r", "r", "r", "r", "r", "r", "r", "r", "r"],
        ),
        "",
        (
            f"> 样本量：金标 {counts.get('gold', 0)} 条、口语化 "
            f"{counts.get('colloquial', 0)} 条、无关 {counts.get('noise', 0)} 条。"
            "单个查询的波动对均值的影响随 N 增大而减小；"
            "**不足 60 条时不要据此判断两组配置的优劣**，应看配对符号检验。"
        ),
        "",
        "## 样本量",
        "",
        render_markdown_table(["组别", "N", "命中判据"], n_rows, aligns=["l", "r", "l"]),
        "",
        "## 口径",
        "",
        (
            "1. **归一化 Recall@5**：`hits / cap` 的宏平均。"
            "`cap = min(5, 该 domain 题库（含 common）中 competency ∈ gold 的题数)`，"
            "`hits` 为检索前 5 条里 competency ∈ gold 的条数。"
            "与历史 0.886 使用同一口径，避免把题库覆盖不足算成算法问题。"
        ),
        "2. **平均相关条数**：`hits` 的均值（不除以 cap）。",
        "3. **Hit@1**：Top1 的 competency ∈ gold 的查询占比。",
        "4. **MRR@5**：第一条相关结果名次的倒数均值；前 5 条无相关记 0。",
        (
            f"5. **noise Top1 命中数**：{counts.get('noise', 0)} 条无关查询中仍然返回了 Top1 的条数"
            f"（越少越好）；**noise 返回**：{counts.get('noise', 0)} 条查询合计返回条数。"
        ),
        (
            "6. `vector` 配置用 `min_score=0.0`，目的是观察纯语义 Top5 的原始能力；"
            "生产配置仍按 `VECTOR_MIN_SCORE` 过滤，且只在 BM25 无结果时补位。"
        ),
        (
            "7. `rrf` 的 BM25 一路取 BM25F 分数 > 0 的前 20 题（**未做覆盖率过滤**），"
            "向量一路取前 20；两路等权 `1/(60+rank)` 融合后取前 5。"
        ),
        "",
        "## 配置说明",
        "",
        render_markdown_table(
            ["配置", "说明"],
            [[f"`{name}`", configs[name]["description"]] for name in CONFIG_ORDER],
            aligns=["l", "l"],
        ),
        "",
        "## 向量链路真实性",
        "",
        (
            "下表来自运行时计数器：`embed_query` 是云端 bge-m3 的真实调用，"
            "`search_question_ids` 是真实 Qdrant 查询；失败次数如实记录，不使用假数据。"
        ),
        "",
        render_markdown_table(
            stats_headers, stats_rows, aligns=["l", "r", "r", "r", "r", "r", "r"]
        ),
        "",
        "## 与历史基线对照（不可直接横比）",
        "",
        render_markdown_table(
            ["来源", "题库", "embedding", "金标 Recall@5", "等权 RRF"],
            [
                [
                    "ADR-009（2026-11-26）",
                    "393",
                    "jina-v2-base-zh 768d（本地 ONNX）",
                    "0.886",
                    "0.791",
                ],
                [
                    "本次",
                    str(environment["question_total"]),
                    environment["embedding"],
                    _fmt(bm25_recall),
                    _fmt(rrf_recall),
                ],
            ],
            aligns=["l", "r", "l", "r", "r"],
        ),
        "",
        (
            "历史值来自 393 道题库 + 本地 jina 768 维 embedding；本次是 "
            f"{environment['question_total']} 道题库 + 云端 bge-m3 1024 维。"
            "题库扩容会改变每个查询的候选池与 cap，换模型会改变向量名次，"
            "因此 0.886 / 0.791 不应被当作本次必须复现的目标值，"
            "只能作为同口径下的方向性参照。"
        ),
        "",
    ]

    consistency = report["consistency"]
    if consistency["bm25_equals_prod_bm25"]:
        lines.extend(
            [
                "## 一致性校验",
                "",
                (
                    "`bm25` 与 `prod_bm25` 的逐条返回结果完全一致，"
                    "说明生产路径在关闭向量时确实等价于 BM25F + 覆盖率过滤。"
                ),
                "",
            ]
        )
    else:
        lines.extend(
            [
                "## 一致性校验",
                "",
                (
                    f"`bm25` 与 `prod_bm25` 有 {len(consistency['mismatches'])} 条查询返回不一致，"
                    "详见 `retrieval.json` 的 `consistency.mismatches`。"
                ),
                "",
            ]
        )

    failures = sum(configs[name]["stats"]["embed_failures"] for name in CONFIG_ORDER)
    if failures:
        lines.extend(
            [
                "## 异常",
                "",
                (
                    f"embedding 调用失败 {failures} 次，向量相关配置的结果不可信；"
                    "错误详情见 `retrieval.json` 各配置的 `stats.embedding_errors`。"
                ),
                "",
            ]
        )
    return "\n".join(lines)


def _build_report(
    configs: dict[str, Any],
    *,
    cases: list[dict[str, Any]],
    published_total: int,
    index_count: int,
    original_flag: bool,
    generated_at: str,
) -> dict[str, Any]:
    counts = Counter(case["kind"] for case in cases)
    return {
        "generated_at": generated_at,
        "dataset": {
            "path": "eval/data/retrieval_gold.jsonl",
            "total": len(cases),
            "counts": {kind: counts.get(kind, 0) for kind in GROUPS},
        },
        "environment": {
            "question_total": published_total,
            "index_count": index_count,
            "index_stale": index_count != published_total,
            "embedding": embedding.describe(),
            "qdrant_url": settings.QDRANT_URL,
            "qdrant_collection": settings.QDRANT_COLLECTION,
            "enable_vector_search_original": original_flag,
            "vector_min_score": settings.VECTOR_MIN_SCORE,
            "min_query_coverage": MIN_QUERY_COVERAGE,
        },
        "params": {"top_k": TOP_K, "rrf_k": RRF_K, "rrf_depth": RRF_DEPTH},
        "configs": configs,
        "consistency": _consistency(configs),
    }


def _print_console(report: dict[str, Any], json_path: Any, md_path: Any) -> None:
    environment = report["environment"]
    dataset = report["dataset"]
    configs = report["configs"]
    print("题库检索离线评估")
    print(
        f"金标集：{dataset['path']}（gold {dataset['counts']['gold']} / "
        f"colloquial {dataset['counts']['colloquial']} / "
        f"noise {dataset['counts']['noise']}）"
    )
    print(f"题库：{environment['question_total']} 道；Qdrant 索引 {environment['index_count']} 条")
    print(f"embedding：{environment['embedding']}")
    print()

    metric_headers = [
        "配置",
        "金标 Recall@5",
        "口语 Recall@5",
        "金标 Hit@1",
        "口语 Hit@1",
        "金标 MRR@5",
        "口语 MRR@5",
        "noise Top1",
        "noise 返回",
    ]
    metric_rows = []
    for name in CONFIG_ORDER:
        config = configs[name]
        gold = config["groups"]["gold"]
        colloq = config["groups"]["colloquial"]
        noise = config["groups"]["noise"]
        metric_rows.append(
            [
                name,
                _fmt(gold.get("recall@5")),
                _fmt(colloq.get("recall@5")),
                _fmt(gold.get("hit@1")),
                _fmt(colloq.get("hit@1")),
                _fmt(gold.get("mrr@5")),
                _fmt(colloq.get("mrr@5")),
                noise.get("top1_hits", 0),
                noise.get("returned", 0),
            ]
        )
    print(
        render_console_table(
            metric_headers, metric_rows, aligns=["l", "r", "r", "r", "r", "r", "r", "r", "r"]
        )
    )
    print()

    stats_headers = [
        "配置",
        "embed_query",
        "成功",
        "失败",
        "向量查询",
        "候选数",
        "补位触发",
    ]
    stats_rows = []
    for name in CONFIG_ORDER:
        stats = configs[name]["stats"]
        stats_rows.append(
            [
                name,
                stats["embed_calls"],
                stats["embed_ok"],
                stats["embed_failures"],
                stats["vector_searches"],
                stats["vector_hits"],
                stats["vector_used"],
            ]
        )
    print("向量链路调用统计（真实云端 embedding + Qdrant）")
    print(
        render_console_table(stats_headers, stats_rows, aligns=["l", "r", "r", "r", "r", "r", "r"])
    )
    print()

    failures = sum(configs[name]["stats"]["embed_failures"] for name in CONFIG_ORDER)
    if failures:
        print(f"❌ embedding 调用失败 {failures} 次，向量结果不可信，详见 JSON。")
    if not report["consistency"]["bm25_equals_prod_bm25"]:
        print("⚠ bm25 与 prod_bm25 存在逐条差异，详见 JSON 的 consistency 字段。")
    print(f"产物：{json_path}")
    print(f"      {md_path}")


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        # Windows 管道默认可能按本地代码页输出，统一成 UTF-8 避免中文乱码
        sys.stdout.reconfigure(encoding="utf-8")

    cases = load_cases(DEFAULT_DATASET)
    counts = Counter(case["kind"] for case in cases)
    # 防呆：金标集只允许扩、不允许被误删或截断。
    # 原先写的是等值断言（20/12/5），2026-12-03 扩充到 69/16/8 后触发；
    # 改成下界，既能防截断，又不挡住后续扩充。
    minimum = {"gold": 20, "colloquial": 12, "noise": 5}
    shortfalls = {
        kind: (dict(counts).get(kind, 0), floor)
        for kind, floor in minimum.items()
        if dict(counts).get(kind, 0) < floor
    }
    if shortfalls:
        detail = "，".join(
            f"{kind} 实际 {got} < 下界 {floor}" for kind, (got, floor) in shortfalls.items()
        )
        raise SystemExit(f"金标集疑似被截断：{detail}")

    original_flag = settings.ENABLE_VECTOR_SEARCH
    db = SessionLocal()
    try:
        pools = {domain: load_question_pool(db, domain) for domain in DOMAINS}
        published_total = len({question.id for pool in pools.values() for question in pool})
        caps = {
            (case["domain"], case["query"]): _cap(pools[case["domain"]], case["gold_competencies"])
            for case in cases
        }

        # 先证明 Qdrant 与 embedding 真的可用，否则向量配置会产生假数字
        client = vector_store.get_client()
        if client is None or not vector_store.collection_ready(client):
            raise SystemExit(
                f"Qdrant 不可用或索引为空（{settings.QDRANT_URL} / "
                f"{settings.QDRANT_COLLECTION}），无法评估向量配置。"
                "请先启动 Qdrant 并运行 scripts/index_questions.py --rebuild。"
            )
        index_count = int(client.count(settings.QDRANT_COLLECTION).count)

        if not embedding.is_available():
            raise SystemExit(f"embedding 不可用：{embedding.describe()}")
        probe = embedding.embed_query("向量连通性探测")
        if len(probe) != settings.EMBEDDING_DIM:
            raise SystemExit(
                f"embedding 返回维度 {len(probe)}，与 EMBEDDING_DIM="
                f"{settings.EMBEDDING_DIM} 不一致，索引无法对齐。"
            )
        print(
            f"连通性检查：embedding={embedding.describe()}，维度={len(probe)}，"
            f"Qdrant 索引={index_count} 条"
        )

        _install_probes()
        configs = {name: _run_config(db, name, cases, pools, caps) for name in CONFIG_ORDER}

        generated_at = timestamp()
        report = _build_report(
            configs,
            cases=cases,
            published_total=published_total,
            index_count=index_count,
            original_flag=original_flag,
            generated_at=generated_at,
        )
        json_path = write_json(RESULTS_DIR / "retrieval.json", report)
        md_path = write_markdown(RESULTS_DIR / "retrieval.md", _build_markdown(report))
        _print_console(report, json_path, md_path)

        failures = sum(configs[name]["stats"]["embed_failures"] for name in CONFIG_ORDER)
        return 2 if failures else 0
    finally:
        # 无论成功失败都恢复原值，避免影响同进程后续调用
        settings.ENABLE_VECTOR_SEARCH = original_flag
        db.close()


if __name__ == "__main__":
    raise SystemExit(main())
