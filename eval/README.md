# eval/：可重复的离线评估

这个目录回答一个问题：**凭什么说这个 agent 好用？** 所有数字都能用命令重跑，
不是拍脑袋填的。结果统一写到 `eval/results/`（JSON + Markdown）。

## 九条评估线

| 脚本 | 测什么 | 关键指标 | 成本 / 耗时 |
|---|---|---|---|
| `run_retrieval.py` | 题库检索：BM25F / 纯向量 / RRF / 生产路径 | 归一化 Recall@5、Hit@1、MRR@5、无关查询误召回 | 37 条 × 5 配置，需 embedding + Qdrant，约 1 分钟 |
| `run_judge_stability.py` | 判卷稳定性与区分度 | 组内分数标准差、verdict 翻转率、强/弱组 AUC | 24 条 × 3 次真实模型，约 4-6 分钟 |
| `label_judge.py` | 真实会话的人工一致率 | 准确率 + Wilson CI、Cohen's kappa + bootstrap CI、混淆矩阵、难例占比 | 30 条已标注，秒级 |
| `run_judge_recheck.py` | **当前代码重判历史回答** | 当前版本 vs 历史分数的一致率、档位改判数 | 30 条 × 2 次，约 8 分钟 |
| `run_judge_calibration.py` | **受控撰写答案**：作者按意图写 good/partial/bad/verbose 各档 | 档位命中率、分档均分、混淆矩阵 | 33 条 × 2 次，约 6 分钟 |
| `run_holdout.py` | **held-out 独立验证**：7 道新题，含"长而泛"探针 | 档位命中率、长-短 partial 分差 | 28 条 × 2 次，约 6 分钟 |
| `run_length_bias.py` | **长度受控对照**：同内容三篇幅，要点覆盖固定 | 加长/压缩的分差、符号检验、覆盖变化 | 5 组 × 3 变体 × 2 次，约 3 分钟 |
| `run_interview_metrics.py` | 面试行为（只读库） | 题数、追问占比、重复题率、能力覆盖率、分数分布 | 秒级 |
| `run_cost_report.py` | 成本 / 延迟 / 缓存 | 分场景 token、成本、P50/P95、缓存命中率、错误率 | 秒级 |

一键跑：

```bash
uv run python -m eval.run_all               # 检索 + 行为 + 成本
uv run python -m eval.run_all --with-judge  # 追加判卷稳定性（会调用真实模型）
```

## 判卷与人工标注的一致率

稳定性（同一模型重复判）不等于"判得准"。人工一致率需要标注：

```bash
uv run python -m eval.label_judge --export 30
# 人工填 eval/data/judge_labels.csv 的 label 列（good/partial/bad，只看题目/要点/回答）
uv run python -m eval.label_judge --score eval/data/judge_labels.csv
```

输出准确率、Cohen's kappa、分类别召回与混淆矩阵。**样本 <50 时 kappa 区间很宽**，
报告里要写明 N，不要写成"判卷准确率 90%"这种没有样本量的结论。

## 口径（写简历/答辩时必须一起说）

- **检索 Recall@5 是归一化的**：`hits / min(5, 该考点在题库里的题数)`，
  避免把"题库本来就没几道这个考点的题"算成算法失败；分母口径变了，数字不可横比。
- **判卷稳定性只测方差**：温度为 0 仍有服务端非确定性；评估时关闭精确缓存，
  否则测到的是缓存。
- **强/弱锚点来自作者自评**（会话 10 扎实、会话 21 水），不是第三方标注；
  AUC 只作方向性证据。
- **成本按 `.env` 单价估算**：换模型必须同时改 `LLM_PRICE_INPUT_PER_1K` /
  `LLM_PRICE_OUTPUT_PER_1K`，否则跨模型对比没有意义。
- **演示数据要标注**：库里含 13 场种子面试，行为指标会受其影响；
  `run_interview_metrics.py` 的报告里同时给出了剔除 demo 的口径。

## 当前基线（2026-11-29）

见各 `results/*.md`；汇总版见仓库根目录 `EVAL.md`。重新跑评估会覆盖这些文件，
改动判卷 prompt / 检索参数后必须重跑并在 PR 里贴 diff 结论。
