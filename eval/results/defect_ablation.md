# 诊断消融：缺陷注入简历

- 生成时间：2026-12-03T19:20:29+08:00
- 样本：30 份合成简历（24 份注入缺陷 + 6 份无缺陷对照），每份诊断 2 次
- 每份只注入 **1 个**缺陷，缺陷类型与位置在写作时固定，模型不知道 ground truth

## 主结果

| 指标 | 数值 | 口径 |
| :--- | ---: | :--- |
| **缺陷检出率（type 命中）** | **95.8%** | 注入类型出现在 issues[].type 中 |
| 缺陷检出率（quote 可定位） | 91.7% | 命中的 issue 给出了能定位到原文的引用 |
| 缺陷检出率（严格） | 91.7% | type 命中且**所有**该类 issue 的 quote 都可定位 |
| **对照严重误报率** | **0.0%** | 无缺陷简历上报出 severity=high 的比例（主指标） |
| 对照任意 issue 率 | 100.0% | 对照简历上出现任意 issue 的比例；含 medium/low 改进建议，属正常 |
| 注入 high 严重度率 | 100.0% | 注入简历上报出 severity=high 的比例，与上行对照 |
| 平均 issue 数（注入 / 对照） | 4.04 / 1.83 | 差值反映模型是否能区分有无缺陷 |
| 总分（注入 / 对照） | 41.0 / 86.8 | 加权总分；差值太小说明分数对缺陷不敏感 |
| quote 可定位比例 | 98.1% | 所有报出的 issue 中，引用能在原文找到的比例 |

## 分缺陷类型

| 缺陷类型 | N | type 命中 | 检出率 | 严格检出率 | 平均 issue 数 |
| :--- | ---: | ---: | ---: | ---: | ---: |
| 信息缺失 | 4 | 3/4 | 75% | 50% | 3.2 |
| 深度不足 | 4 | 4/4 | 100% | 100% | 4.0 |
| 缺量化 | 4 | 4/4 | 100% | 100% | 4.5 |
| 与岗位无关 | 4 | 4/4 | 100% | 100% | 3.8 |
| 结构混乱 | 4 | 4/4 | 100% | 100% | 4.5 |
| 措辞空话 | 4 | 4/4 | 100% | 100% | 4.2 |

## 模型报出的类型分布

看模型是否偏爱某几类（偏爱的类别检出率会虚高）。

| 类型 | 出现次数 |
| :--- | ---: |
| 缺量化 | 37 |
| 信息缺失 | 20 |
| 结构混乱 | 15 |
| 措辞空话 | 15 |
| 深度不足 | 13 |
| 与岗位无关 | 8 |

## 逐份明细

| id | 注入缺陷 | 字数 | issue 数 | 报出的类型 | 检出 | 总分 |
| :--- | :--- | ---: | ---: | :--- | :--- | ---: |
| quant-01 | 缺量化 | 558 | 4 | quantification/quantification/completeness/quantification | 命中 | 62 |
| quant-02 | 缺量化 | 512 | 4 | quantification/quantification/quantification/completeness | 命中 | 58 |
| quant-03 | 缺量化 | 502 | 5 | quantification/quantification/quantification/depth/completeness | 命中 | 59 |
| quant-04 | 缺量化 | 473 | 5 | quantification/quantification/structure/completeness/completeness | 命中 | 58 |
| struct-01 | 结构混乱 | 484 | 5 | structure/quantification/quantification/depth/completeness | 命中 | 56 |
| struct-02 | 结构混乱 | 435 | 4 | structure/quantification/quantification/depth | 命中 | 58 |
| struct-03 | 结构混乱 | 457 | 4 | structure/quantification/quantification/wording | 命中 | 58 |
| struct-04 | 结构混乱 | 416 | 5 | structure/quantification/quantification/depth/wording | 命中 | 58 |
| relev-01 | 与岗位无关 | 514 | 4 | relevance/quantification/depth/wording | 命中 | 36 |
| relev-02 | 与岗位无关 | 434 | 4 | relevance/quantification/completeness/wording | 命中 | 53 |
| relev-03 | 与岗位无关 | 466 | 4 | quantification/relevance/completeness/wording | 命中 | 57 |
| relev-04 | 与岗位无关 | 429 | 3 | relevance/quantification/depth | 命中 | 36 |
| depth-01 | 深度不足 | 491 | 4 | quantification/structure/depth/wording | 命中 | 39 |
| depth-02 | 深度不足 | 441 | 4 | quantification/structure/wording/depth | 命中 | 40 |
| depth-03 | 深度不足 | 497 | 4 | quantification/structure/depth/wording | 命中 | 37 |
| depth-04 | 深度不足 | 451 | 4 | quantification/structure/depth/wording | 命中 | 37 |
| compl-01 | 信息缺失 | 435 | 3 | quantification/completeness/wording | 命中 | 21 |
| compl-02 | 信息缺失 | 437 | 4 | quantification/depth/structure/completeness | 命中 | 24 |
| compl-03 | 信息缺失 | 470 | 3 | quantification/depth/structure | **漏检** | 41 |
| compl-04 | 信息缺失 | 441 | 3 | quantification/completeness/wording | 命中 | 23 |
| wording-01 | 措辞空话 | 564 | 4 | quantification/completeness/wording/completeness | 命中 | 10 |
| wording-02 | 措辞空话 | 495 | 5 | quantification/completeness/completeness/wording/quantification | 命中 | 27 |
| wording-03 | 措辞空话 | 488 | 4 | quantification/completeness/wording/relevance | 命中 | 26 |
| wording-04 | 措辞空话 | 491 | 4 | quantification/completeness/wording/structure | 命中 | 10 |
| clean-01 | 对照（无缺陷） | 840 | 2 | structure/quantification | 对照 | 88 |
| clean-02 | 对照（无缺陷） | 792 | 1 | completeness | 对照 | 86 |
| clean-03 | 对照（无缺陷） | 855 | 1 | completeness | 对照 | 90 |
| clean-04 | 对照（无缺陷） | 750 | 2 | relevance/depth | 对照 | 85 |
| clean-05 | 对照（无缺陷） | 697 | 3 | relevance/completeness/structure | 对照 | 84 |
| clean-06 | 对照（无缺陷） | 804 | 2 | structure/relevance | 对照 | 88 |

## 口径与局限

1. **检出 = 类型命中**，不是「位置完全一致」。诊断最多给 6 条 issue，模型可能用不同的 type 描述同一个问题（例如把缺量化说成 structure），这类「相邻类型误判」计为漏检，因此本指标偏保守。
2. **误报率的分母只有对照简历**：无缺陷简历上仍报 issue 说明模型在「凑数」。但真实简历几乎都有可改进处，所以这里测的是「对优质简历是否过度挑剔」。
3. **合成简历不是真实简历**：缺陷由写作时刻意注入，比真实场景更干净、更好判；真实简历的缺陷往往是混合且模糊的，实际表现可能低于本结果。
4. **每类只有 4 份**：单类检出率的粒度是 25%，不要做小数点级比较；总体检出率（24 份）更可信。
