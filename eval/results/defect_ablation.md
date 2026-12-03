# 诊断消融：缺陷注入简历

- 生成时间：2026-12-03T13:17:06+08:00
- 样本：30 份合成简历（24 份注入缺陷 + 6 份无缺陷对照），每份诊断 1 次
- 每份只注入 **1 个**缺陷，缺陷类型与位置在写作时固定，模型不知道 ground truth

## 主结果

| 指标 | 数值 | 口径 |
| :--- | ---: | :--- |
| **缺陷检出率（type 命中）** | **91.7%** | 注入类型出现在 issues[].type 中 |
| 缺陷检出率（quote 可定位） | 87.5% | 命中的 issue 给出了能定位到原文的引用 |
| 缺陷检出率（严格） | 83.3% | type 命中且**所有**该类 issue 的 quote 都可定位 |
| **对照误报率** | **100.0%** | 无缺陷简历上仍报出 issue 的比例 |
| 平均 issue 数（注入 / 对照） | 4.5 / 3.33 | 差值反映模型是否能区分有无缺陷 |
| 总分（注入 / 对照） | 32.2 / 79.2 | 加权总分；差值太小说明分数对缺陷不敏感 |
| quote 可定位比例 | 97.7% | 所有报出的 issue 中，引用能在原文找到的比例 |

## 分缺陷类型

| 缺陷类型 | N | type 命中 | 检出率 | 严格检出率 | 平均 issue 数 |
| :--- | ---: | ---: | ---: | ---: | ---: |
| 信息缺失 | 4 | 4/4 | 100% | 50% | 4.2 |
| 深度不足 | 4 | 2/4 | 50% | 50% | 4.5 |
| 缺量化 | 4 | 4/4 | 100% | 100% | 5.0 |
| 与岗位无关 | 4 | 4/4 | 100% | 100% | 4.2 |
| 结构混乱 | 4 | 4/4 | 100% | 100% | 4.8 |
| 措辞空话 | 4 | 4/4 | 100% | 100% | 4.2 |

## 模型报出的类型分布

看模型是否偏爱某几类（偏爱的类别检出率会虚高）。

| 类型 | 出现次数 |
| :--- | ---: |
| 缺量化 | 34 |
| 信息缺失 | 27 |
| 深度不足 | 23 |
| 结构混乱 | 21 |
| 措辞空话 | 18 |
| 与岗位无关 | 5 |

## 逐份明细

| id | 注入缺陷 | 字数 | issue 数 | 报出的类型 | 检出 | 总分 |
| :--- | :--- | ---: | ---: | :--- | :--- | ---: |
| quant-01 | 缺量化 | 558 | 5 | quantification/quantification/depth/relevance/completeness | 命中 | 59 |
| quant-02 | 缺量化 | 512 | 5 | quantification/quantification/depth/completeness/wording | 命中 | 60 |
| quant-03 | 缺量化 | 502 | 5 | quantification/quantification/depth/structure/completeness | 命中 | 58 |
| quant-04 | 缺量化 | 473 | 5 | quantification/quantification/quantification/depth/structure | 命中 | 57 |
| struct-01 | 结构混乱 | 484 | 5 | structure/quantification/depth/quantification/wording | 命中 | 28 |
| struct-02 | 结构混乱 | 435 | 5 | structure/quantification/depth/wording/completeness | 命中 | 44 |
| struct-03 | 结构混乱 | 457 | 4 | structure/quantification/quantification/wording | 命中 | 54 |
| struct-04 | 结构混乱 | 416 | 5 | structure/quantification/depth/wording/completeness | 命中 | 38 |
| relev-01 | 与岗位无关 | 514 | 4 | relevance/depth/quantification/completeness | 命中 | 24 |
| relev-02 | 与岗位无关 | 434 | 5 | relevance/quantification/depth/structure/completeness | 命中 | 32 |
| relev-03 | 与岗位无关 | 466 | 4 | relevance/quantification/depth/completeness | 命中 | 22 |
| relev-04 | 与岗位无关 | 429 | 4 | relevance/quantification/depth/completeness | 命中 | 29 |
| depth-01 | 深度不足 | 491 | 5 | quantification/structure/completeness/wording/depth | 命中 | 32 |
| depth-02 | 深度不足 | 441 | 4 | quantification/structure/wording/completeness | **漏检** | 32 |
| depth-03 | 深度不足 | 497 | 4 | quantification/structure/wording/completeness | **漏检** | 32 |
| depth-04 | 深度不足 | 451 | 5 | quantification/structure/depth/completeness/wording | 命中 | 32 |
| compl-01 | 信息缺失 | 435 | 4 | quantification/completeness/structure/wording | 命中 | 19 |
| compl-02 | 信息缺失 | 437 | 4 | quantification/depth/structure/completeness | 命中 | 16 |
| compl-03 | 信息缺失 | 470 | 4 | structure/quantification/depth/completeness | 命中 | 29 |
| compl-04 | 信息缺失 | 441 | 5 | quantification/completeness/structure/completeness/wording | 命中 | 16 |
| wording-01 | 措辞空话 | 564 | 5 | quantification/depth/wording/completeness/structure | 命中 | 12 |
| wording-02 | 措辞空话 | 495 | 4 | quantification/depth/completeness/wording | 命中 | 16 |
| wording-03 | 措辞空话 | 488 | 4 | quantification/depth/wording/completeness | 命中 | 17 |
| wording-04 | 措辞空话 | 491 | 4 | quantification/depth/completeness/wording | 命中 | 16 |
| clean-01 | 对照（无缺陷） | 507 | 3 | completeness/structure/wording | 对照 | 77 |
| clean-02 | 对照（无缺陷） | 449 | 3 | completeness/depth/structure | 对照 | 80 |
| clean-03 | 对照（无缺陷） | 507 | 4 | completeness/structure/quantification/wording | 对照 | 81 |
| clean-04 | 对照（无缺陷） | 470 | 3 | completeness/depth/structure | 对照 | 82 |
| clean-05 | 对照（无缺陷） | 448 | 4 | completeness/depth/wording/quantification | 对照 | 78 |
| clean-06 | 对照（无缺陷） | 479 | 3 | depth/structure/quantification | 对照 | 77 |

## 口径与局限

1. **检出 = 类型命中**，不是「位置完全一致」。诊断最多给 6 条 issue，模型可能用不同的 type 描述同一个问题（例如把缺量化说成 structure），这类「相邻类型误判」计为漏检，因此本指标偏保守。
2. **误报率的分母只有对照简历**：无缺陷简历上仍报 issue 说明模型在「凑数」。但真实简历几乎都有可改进处，所以这里测的是「对优质简历是否过度挑剔」。
3. **合成简历不是真实简历**：缺陷由写作时刻意注入，比真实场景更干净、更好判；真实简历的缺陷往往是混合且模糊的，实际表现可能低于本结果。
4. **每类只有 4 份**：单类检出率的粒度是 25%，不要做小数点级比较；总体检出率（24 份）更可信。
