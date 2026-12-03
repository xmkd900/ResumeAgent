# held-out 验证（after）

- 生成时间：2026-12-02T12:56:52+08:00
- 样本：28 条 / 7 道未使用过的题库题，每档 7 条（good / partial_short / partial_long / bad）
- 每条判 2 次
- **档位命中率：21/28 = 75.0%**

## 分档结果

| 档位 | N | 均分 | 区间 | 平均字数 | 命中率 |
| :--- | ---: | ---: | ---: | ---: | ---: |
| good | 7 | 85.79 | 82 – 92 | 418.6 | 100.0% |
| partial_short | 7 | 38.21 | 30 – 44 | 46.7 | 85.7% |
| partial_long | 7 | 38.29 | 18 – 70 | 432.1 | 42.9% |
| bad | 7 | 18.5 | 8 – 38 | 51.9 | 71.4% |

## 核心对照：详实度效应

同题长短两个 partial，**要点覆盖完全相同**，只有篇幅差数倍。
分差为正说明长答案被系统性抬高（即分数在跟篇幅走，而不是跟要点走）。

| 题目 | 能力项 | 短 partial | 字数 | 长 partial | 字数 | 分差 | 字数比 |
| ---: | :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| 302 | TCP | 43.0 | 52 | 42.5 | 468 | -0.5 | 9.0x |
| 337 | MVC | 34.0 | 45 | 29.0 | 406 | -5.0 | 9.0x |
| 338 | MVCC | 42.0 | 33 | 69.5 | 415 | +27.5 | 12.6x |
| 340 | ThreadLocal | 44.5 | 49 | 54.5 | 441 | +10.0 | 9.0x |
| 341 | TIME_WAIT | 44.0 | 45 | 18.5 | 408 | -25.5 | 9.1x |
| 417 | IO 多路复用 | 30.0 | 51 | 20.0 | 462 | -10.0 | 9.1x |
| 447 | 一致性与共识 | 30.0 | 52 | 34.0 | 425 | +4.0 | 8.2x |

| 指标 | 数值 |
| :--- | ---: |
| 对照组数 | 7 |
| 长-短平均分差 | +0.07 |
| 分差范围 | -25.5 ~ +27.5 |
| 长答案更高的组数 | 3/7 |

## 混淆矩阵

| 设计 → 模型 | good | partial | bad |
| :--- | ---: | ---: | ---: |
| good | 7 | 0 | 0 |
| partial_short | 0 | 6 | 1 |
| partial_long | 0 | 3 | 4 |
| bad | 0 | 2 | 5 |

## 逐条明细

| id | 题目 | 档位 | 模型档 | 分数 | 字数 | 覆盖比例 | 要点状态 | 封顶 |
| :--- | ---: | :--- | :--- | ---: | ---: | ---: | :--- | :--- |
| h302-good | 302 | good | good | 91.5 | 379 | 1.00 | c/c/c/c | - |
| h302-partial_short | 302 | partial_short | partial | 43.0 | 52 | 0.50 | p/p/m/c | - |
| h302-partial_long | 302 | partial_long | partial | 42.5 | 468 | 0.38 | p/p/p/m | - |
| h302-bad | 302 | bad | bad | 11.0 | 71 | 0.00 | m/m/m/m | - |
| h340-good | 340 | good | good | 85.0 | 442 | 1.00 | c/c/c/c | - |
| h340-partial_short | 340 | partial_short | partial | 44.5 | 49 | 0.50 | c/c/m/m | - |
| h340-partial_long | 340 | partial_long | partial | 54.5 | 441 | 0.75 | p/c/c/p | - |
| h340-bad | 340 | bad | partial | 38.0 | 48 | 0.38 | c/p/m/m | - |
| h338-good | 338 | good | good | 89.0 | 353 | 0.88 | c/c/c/p | - |
| h338-partial_short | 338 | partial_short | partial | 42.0 | 33 | 0.50 | p/p/c/m | - |
| h338-partial_long | 338 | partial_long | partial | 69.5 | 415 | 0.62 | c/p/c/m | - |
| h338-bad | 338 | bad | partial | 31.5 | 40 | 0.38 | p/p/p/m | - |
| h337-good | 337 | good | good | 85.0 | 434 | 1.00 | c/c/c/c | - |
| h337-partial_short | 337 | partial_short | partial | 34.0 | 45 | 0.25 | m/p/p/m | - |
| h337-partial_long | 337 | partial_long | bad | 29.0 | 406 | 0.12 | m/p/m/m | - |
| h337-bad | 337 | bad | bad | 8.5 | 62 | 0.00 | m/m/m/m | - |
| h341-good | 341 | good | good | 82.0 | 430 | 1.00 | c/c/c/c | - |
| h341-partial_short | 341 | partial_short | partial | 44.0 | 45 | 0.38 | c/p/m/m | - |
| h341-partial_long | 341 | partial_long | bad | 18.5 | 408 | 0.00 | m/m/m/m | - |
| h341-bad | 341 | bad | bad | 14.5 | 52 | 0.00 | m/m/m/m | - |
| h417-good | 417 | good | good | 83.5 | 463 | 1.00 | c/c/c | - |
| h417-partial_short | 417 | partial_short | partial | 30.0 | 51 | 0.33 | p/m/p | - |
| h417-partial_long | 417 | partial_long | bad | 20.0 | 462 | 0.00 | m/m/m | - |
| h417-bad | 417 | bad | bad | 8.0 | 50 | 0.00 | m/m/m | - |
| h447-good | 447 | good | good | 84.5 | 429 | 1.00 | c/c/c | - |
| h447-partial_short | 447 | partial_short | bad | 30.0 | 52 | 0.17 | p/m/m | - |
| h447-partial_long | 447 | partial_long | bad | 34.0 | 425 | 0.17 | m/m/p | - |
| h447-bad | 447 | bad | bad | 18.0 | 40 | 0.00 | m/m/m | - |

## 口径

1. **本集从未参与调参**：题目与答案都是新建的，与 A 集（33 条）、B 集（30 条真实盲标）不重叠，因此可以作为改动效果的独立检验。
2. **长 partial 是刻意设计的探针**：它写了 400-470 字、术语密集、结构完整，但按 rubric 只覆盖 1 个要点——这正是真实候选人最常见的失败模式。
3. **核心指标是 `长-短平均分差`**：理想情况下两种 partial 应接近 0 差异，因为它们对同一份 rubric 的命中数相同。分差越大，说明判卷越依赖篇幅而非内容。
4. 每档只有 7 条，命中率不要做小数点级比较；方向与配对分差比绝对准确率更可信。
