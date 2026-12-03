# 判卷校准实验（受控撰写答案）

- 生成时间：2026-12-02T13:03:16+08:00
- 样本：33 条答案 / 10 道题库真题，每题 4 档（good / partial / bad / verbose_partial）
- 每条判 2 次；标签在撰写答案时确定，判卷模型看不到标签
- **档位命中率：27/33 = 81.8%**

## 分档结果

| 设计档位 | N | 模型均分 | 分数区间 | 档位命中率 | 落在期望区间 | 平均字数 |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| good | 10 | 88.2 | 86 – 90 | 100.0% | 100.0% | 451.0 |
| partial | 10 | 51.65 | 36 – 67 | 90.0% | 10.0% | 133.6 |
| bad | 10 | 18.85 | 8 – 34 | 80.0% | 100.0% | 100.0 |
| verbose_partial | 3 | 47.17 | 44 – 53 | 0.0% | 0.0% | 443.7 |

## 混淆矩阵（设计 → 模型）

| 设计 \ 模型 | good | partial | bad |
| :--- | ---: | ---: | ---: |
| good | 10 | 0 | 0 |
| partial | 1 | 9 | 0 |
| bad | 0 | 2 | 8 |
| verbose_partial | 0 | 1 | 2 |

## 长度偏置探针

同题对比「冗长但空洞」与「明显不会」：前者字数多 3-4 倍、术语密集，但要点覆盖率同样很低。

**注意这个探针的局限**：它同时改变了篇幅和内容类型（术语堆砌 vs 直接不会），
所以分差只能说明「模型没有被术语唬住」，不能单独证明长度效应。
要隔离长度变量，见 `eval/run_length_bias.py` 的受控对照（同内容只改篇幅）。

| 题目 | 能力项 | 冗长答案分 | 字数 | 期望覆盖 | bad 分 | 字数 | 分差 | 模型档位 |
| ---: | :--- | ---: | ---: | ---: | ---: | ---: | ---: | :--- |
| 204 | TCP | 44.0 | 384 | 0.12 | 7.5 | 69 | +36.5 | partial |
| 209 | AQS | 44.5 | 549 | 0.00 | 25.0 | 150 | +19.5 | bad |
| 210 | CAS | 53.0 | 398 | 0.12 | 9.5 | 132 | +43.5 | bad |

- 全部样本的长度 × 分数 Spearman：**0.723**

## 逐条明细

| id | 题目 | 设计档 | 模型档 | 分数 | 期望覆盖 | 模型要点状态 | capped_by |
| :--- | ---: | :--- | :--- | ---: | ---: | :--- | :--- |
| q209-good | 209 | good | good | 86.5 | 1.00 | c/c/c/c | - |
| q209-partial | 209 | partial | partial | 50.5 | 0.25 | c/c/p/m | - |
| q209-bad | 209 | bad | bad | 25.0 | 0.00 | m/m/p/m | - |
| q209-verbose_partial | 209 | verbose_partial | bad | 44.5 | 0.00 | m/p/m/m | - |
| q210-good | 210 | good | good | 88.0 | 1.00 | c/c/c/c | - |
| q210-partial | 210 | partial | partial | 67.0 | 0.25 | c/c/p/m | - |
| q210-bad | 210 | bad | bad | 9.5 | 0.00 | m/m/m/m | - |
| q210-verbose_partial | 210 | verbose_partial | bad | 53.0 | 0.12 | p/m/m/m | - |
| q42-good | 42 | good | good | 89.0 | 1.00 | c/c/c | - |
| q42-partial | 42 | partial | partial | 51.5 | 0.33 | p/c/p | - |
| q42-bad | 42 | bad | bad | 33.5 | 0.00 | m/p/m | - |
| q203-good | 203 | good | good | 89.5 | 1.00 | c/c/c/c | - |
| q203-partial | 203 | partial | partial | 36.5 | 0.25 | p/c/m/m | - |
| q203-bad | 203 | bad | bad | 8.0 | 0.00 | m/m/m/m | - |
| q492-good | 492 | good | good | 86.0 | 1.00 | c/c/c | - |
| q492-partial | 492 | partial | partial | 43.0 | 0.33 | p/p/p | - |
| q492-bad | 492 | bad | partial | 32.0 | 0.00 | p/p/m | - |
| q45-good | 45 | good | good | 88.0 | 1.00 | c/c/c | - |
| q45-partial | 45 | partial | partial | 54.0 | 0.50 | p/c/p | - |
| q45-bad | 45 | bad | bad | 14.5 | 0.00 | m/m/m | - |
| q21-good | 21 | good | good | 90.0 | 1.00 | c/c/c | - |
| q21-partial | 21 | partial | partial | 49.5 | 0.50 | p/p/c | - |
| q21-bad | 21 | bad | partial | 30.0 | 0.00 | p/p/p | - |
| q48-good | 48 | good | good | 87.5 | 1.00 | c/c/c | - |
| q48-partial | 48 | partial | partial | 47.0 | 0.33 | c/p/m | - |
| q48-bad | 48 | bad | bad | 10.0 | 0.00 | m/m/m | - |
| q41-good | 41 | good | good | 87.0 | 1.00 | c/c/c | - |
| q41-partial | 41 | partial | good | 59.5 | 0.50 | c/c/c | - |
| q41-bad | 41 | bad | bad | 18.5 | 0.00 | m/m/m | - |
| q204-good | 204 | good | good | 90.5 | 1.00 | c/c/c/c | - |
| q204-partial | 204 | partial | partial | 58.0 | 0.38 | c/c/p/p | - |
| q204-bad | 204 | bad | bad | 7.5 | 0.00 | m/m/m/m | - |
| q204-verbose_partial | 204 | verbose_partial | partial | 44.0 | 0.12 | p/m/m/p | - |

## 口径

1. **标签独立于判卷**：答案按设计意图撰写，逐点状态在撰写时确定；模型判卷时只拿到题目、要点与回答。
2. **期望覆盖**用判卷模块自己的三态语义折算：`(covered + 0.5 × partial) / 要点数`，与 `score_judgement` 同公式，因此覆盖分可直接预算。
3. **verbose_partial 是探针不是档位**：它模拟「背了很多术语但没答到点」的候选人，正确结果应当与 bad 拉不开太多；若被判 good，则说明长度偏置确实存在。
4. 本题库题目的要点数为 3-4 条，粒度较粗；命中率不要与之前 30 条真实标注（73.3%）直接相加，两者样本来源不同，应并列陈述。
