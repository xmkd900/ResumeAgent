# 题库检索离线评估

- 生成时间：2026-11-29T18:17:34+08:00
- 金标集：`eval/data/retrieval_gold.jsonl`，共 37 条
- 题库：522 道已发布题；Qdrant `interview_questions` 索引 522 条
- embedding：`openai:BAAI/bge-m3:1024d`
- 关键参数：TOP_K=5，RRF k=60（两路各取前 20），MIN_QUERY_COVERAGE=0.25，VECTOR_MIN_SCORE=0.6
- `ENABLE_VECTOR_SEARCH` 运行前原值：`True`（评估结束后已恢复）

## 主结果

| 配置 | 金标 Recall@5 | 金标 平均相关 | 金标 Hit@1 | 金标 MRR@5 | 口语 Recall@5 | 口语 平均相关 | 口语 Hit@1 | 口语 MRR@5 | noise Top1 | noise 返回 |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `bm25`（BM25F） | 0.843 | 3.80 | 0.900 | 0.942 | 0.192 | 0.92 | 0.333 | 0.475 | 2 | 8 |
| `vector`（纯向量） | 0.662 | 2.95 | 0.900 | 0.929 | 0.362 | 1.67 | 0.500 | 0.639 | 5 | 25 |
| `rrf`（RRF 等权） | 0.776 | 3.50 | 0.950 | 0.967 | 0.292 | 1.33 | 0.417 | 0.579 | 5 | 25 |
| `prod_bm25`（生产·向量关） | 0.843 | 3.80 | 0.900 | 0.942 | 0.192 | 0.92 | 0.333 | 0.475 | 2 | 8 |
| `prod_vector`（生产·向量开） | 0.843 | 3.80 | 0.900 | 0.942 | 0.208 | 1.00 | 0.417 | 0.558 | 2 | 8 |

> 样本量小（金标 20 条、口语化 12 条、无关 5 条），差异需谨慎解读；单个查询的波动就能改变 0.01-0.03 的均值。

## 样本量

| 组别 | N | 命中判据 |
| :--- | ---: | :--- |
| gold | 20 | competency ∈ gold_competencies |
| colloquial | 12 | competency ∈ gold_competencies |
| noise | 5 | 无金标；看是否仍返回 Top1（越少越好） |

## 口径

1. **归一化 Recall@5**：`hits / cap` 的宏平均。`cap = min(5, 该 domain 题库（含 common）中 competency ∈ gold 的题数)`，`hits` 为检索前 5 条里 competency ∈ gold 的条数。与历史 0.886 使用同一口径，避免把题库覆盖不足算成算法问题。
2. **平均相关条数**：`hits` 的均值（不除以 cap）。
3. **Hit@1**：Top1 的 competency ∈ gold 的查询占比。
4. **MRR@5**：第一条相关结果名次的倒数均值；前 5 条无相关记 0。
5. **noise Top1 命中数**：5 条无关查询中仍然返回了 Top1 的条数（越少越好）；**noise 返回**：5 条查询合计返回条数。
6. `vector` 配置用 `min_score=0.0`，目的是观察纯语义 Top5 的原始能力；生产配置仍按 `VECTOR_MIN_SCORE` 过滤，且只在 BM25 无结果时补位。
7. `rrf` 的 BM25 一路取 BM25F 分数 > 0 的前 20 题（**未做覆盖率过滤**），向量一路取前 20；两路等权 `1/(60+rank)` 融合后取前 5。

## 配置说明

| 配置 | 说明 |
| :--- | :--- |
| `bm25` | rank_by_bm25f + _filter_relevance，取前 5 |
| `vector` | search_question_ids(min_score=0.0)，按 id 回表，不做 competency/difficulty 过滤 |
| `rrf` | BM25 排序与向量排序各取前 20，k=60 等权融合，取前 5 |
| `prod_bm25` | search_bank_outcome，临时 ENABLE_VECTOR_SEARCH=False |
| `prod_vector` | search_bank_outcome，临时 ENABLE_VECTOR_SEARCH=True（向量仅补位） |

## 向量链路真实性

下表来自运行时计数器：`embed_query` 是云端 bge-m3 的真实调用，`search_question_ids` 是真实 Qdrant 查询；失败次数如实记录，不使用假数据。

| 配置 | embed_query 调用 | 成功 | 失败 | search_question_ids 调用 | 向量候选数 | 向量补位触发 |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| `bm25` | 0 | 0 | 0 | 0 | 0 | 0 |
| `vector` | 37 | 37 | 0 | 37 | 185 | 0 |
| `rrf` | 37 | 37 | 0 | 37 | 740 | 0 |
| `prod_bm25` | 0 | 0 | 0 | 0 | 0 | 0 |
| `prod_vector` | 5 | 5 | 0 | 5 | 6 | 2 |

## 与历史基线对照（不可直接横比）

| 来源 | 题库 | embedding | 金标 Recall@5 | 等权 RRF |
| :--- | ---: | :--- | ---: | ---: |
| ADR-009（2026-11-26） | 393 | jina-v2-base-zh 768d（本地 ONNX） | 0.886 | 0.791 |
| 本次 | 522 | openai:BAAI/bge-m3:1024d | 0.843 | 0.776 |

历史值来自 393 道题库 + 本地 jina 768 维 embedding；本次是 522 道题库 + 云端 bge-m3 1024 维。题库扩容会改变每个查询的候选池与 cap，换模型会改变向量名次，因此 0.886 / 0.791 不应被当作本次必须复现的目标值，只能作为同口径下的方向性参照。

## 一致性校验

`bm25` 与 `prod_bm25` 的逐条返回结果完全一致，说明生产路径在关闭向量时确实等价于 BM25F + 覆盖率过滤。
