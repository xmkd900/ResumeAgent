# 诊断消融：数据质量诊断与语义命中复核

- 生成时间：2026-12-03T19:20:47+08:00
- 样本：30 份（注入 24 + 对照 6）

## 一、上一轮的结论被推翻了：不是数据差，是口径错

上一轮（12-03 首测）的结论是「误报率不可用，因为对照简历用了占位公司名、缺年份」。
本轮把 6 份对照简历全部重造（真实公司名、`YYYY.MM - YYYY.MM` 起止时间、附带岗位 JD），
重跑后误报率**仍然是 100%**——证明上面的解释不成立。

重造后的数据质量（已达标）：

| 检查项 | 重造后 | 说明 |
| :--- | ---: | :--- |
| 对照简历含占位公司/学校名 | **0/6** | 已全部换成真实企业名与院校名 |
| 对照简历缺起止年月 | **0/6** | 每段经历都有 `YYYY.MM - YYYY.MM` |
| 全批含占位名 | 22/30 | 注入组沿用原样，未改动 |

**那么 100% 是怎么来的？看模型实际报了什么：**

| 分组 | high | medium | low | 均分 |
| :--- | ---: | ---: | ---: | ---: |
| 对照（无缺陷） | 0 | 5 | 6 | 86.8 |
| 注入（有缺陷） | 24 | 34 | 10 | 41.0 |

对照简历上**没有任何一条 severity=high 的 issue**（0/6），报出的全是 medium/low；而注入简历 24/24 都报出了 high。

重新看那些「误报」的内容：`项目经历与工作经历重合，建议补充架构图设计`、`可补充职业规划`——这是**对 83-88 分简历的可选改进建议**，不是把好简历判成坏简历。

> **口径修正**：误报率应按「对照简历上报出 severity=high 的比例」计算，
> 而不是「出现任意 issue 的比例」。按老口径等于要求模型对优质简历零建议，
> 这个标准本身不合理——上一轮据此说「误报率不可用」是错判。

## 二、分数区分度：两组完全不重叠

| 指标 | 数值 |
| :--- | ---: |
| 对照分数区间 | 84 – 90 |
| 注入分数区间 | 10 – 62 |
| 均分差 | 45.8 |
| 区间是否重叠 | **完全不重叠** |

**这是本批数据最硬的结论**：24 份注入简历的最高分是 62，6 份对照简历的最低分是 84，中间空了 22 分。在这个二分类意义下（有缺陷 / 无缺陷），诊断的区分度是 100%。

## 三、检出率：类型命中 vs 语义命中

主脚本按 `issues[].type` 精确匹配。但注入 `depth`（没讲难点/方案）时，
模型完全可能把它写成 `structure`（「未呈现技术选型、架构设计或核心难点」）——
**语义命中，类型不同**。下表给出两种口径：

| 口径 | 检出数 | 检出率 | 说明 |
| :--- | ---: | ---: | :--- |
| 类型精确命中 | 23/24 | 95.8% | issues[].type 与注入类型完全一致（自动化，可复现） |
| **语义命中** | **23/24** | **95.8%** | 人工判定：类型不同但语义指向同一缺陷（偏乐观） |

两者相差 +0.0%。**对外引用建议用类型精确命中（95.8%）**，
因为它可复现、不依赖人工判断；语义命中作为补充说明模型「其实看到了问题」。

语义判定规则（可复核）：

| 注入类型 | 判定规则 |
| :--- | :--- |
| depth | issue 为 depth 或 structure，且 problem 里出现「难点/选型/架构/取舍/方案」等词 |
| quantification | issue 为 quantification |
| structure | issue 为 structure |
| relevance | issue 为 relevance 或 structure（岗位不匹配常被归到结构/表达） |
| completeness | issue 为 completeness |
| wording | issue 为 wording |

## 四、分缺陷类型

| 缺陷类型 | N | 类型命中 | 语义命中 | 类型检出率 | 语义检出率 |
| :--- | ---: | ---: | ---: | ---: | ---: |
| completeness | 4 | 3/4 | 3/4 | 75% | 75% |
| depth | 4 | 4/4 | 4/4 | 100% | 100% |
| quantification | 4 | 4/4 | 4/4 | 100% | 100% |
| relevance | 4 | 4/4 | 4/4 | 100% | 100% |
| structure | 4 | 4/4 | 4/4 | 100% | 100% |
| wording | 4 | 4/4 | 4/4 | 100% | 100% |

## 五、逐份判定

| id | 注入缺陷 | 类型命中 | 语义命中 | 模型报出的类型 |
| :--- | :--- | :--- | :--- | :--- |
| quant-01 | quantification | 是 | 是（记为 quantification） | quantification/quantification/completeness/quantification |
| quant-02 | quantification | 是 | 是（记为 quantification） | quantification/quantification/quantification/completeness |
| quant-03 | quantification | 是 | 是（记为 quantification） | quantification/quantification/quantification/depth/completeness |
| quant-04 | quantification | 是 | 是（记为 quantification） | quantification/quantification/structure/completeness/completeness |
| struct-01 | structure | 是 | 是（记为 structure） | structure/quantification/quantification/depth/completeness |
| struct-02 | structure | 是 | 是（记为 structure） | structure/quantification/quantification/depth |
| struct-03 | structure | 是 | 是（记为 structure） | structure/quantification/quantification/wording |
| struct-04 | structure | 是 | 是（记为 structure） | structure/quantification/quantification/depth/wording |
| relev-01 | relevance | 是 | 是（记为 relevance） | relevance/quantification/depth/wording |
| relev-02 | relevance | 是 | 是（记为 relevance） | relevance/quantification/completeness/wording |
| relev-03 | relevance | 是 | 是（记为 relevance） | quantification/relevance/completeness/wording |
| relev-04 | relevance | 是 | 是（记为 relevance） | relevance/quantification/depth |
| depth-01 | depth | 是 | 是（记为 depth） | quantification/structure/depth/wording |
| depth-02 | depth | 是 | 是（记为 structure） | quantification/structure/wording/depth |
| depth-03 | depth | 是 | 是（记为 structure） | quantification/structure/depth/wording |
| depth-04 | depth | 是 | 是（记为 depth） | quantification/structure/depth/wording |
| compl-01 | completeness | 是 | 是（记为 completeness） | quantification/completeness/wording |
| compl-02 | completeness | 是 | 是（记为 completeness） | quantification/depth/structure/completeness |
| compl-03 | completeness | 否 | 否 | quantification/depth/structure |
| compl-04 | completeness | 是 | 是（记为 completeness） | quantification/completeness/wording |
| wording-01 | wording | 是 | 是（记为 wording） | quantification/completeness/wording/completeness |
| wording-02 | wording | 是 | 是（记为 wording） | quantification/completeness/completeness/wording/quantification |
| wording-03 | wording | 是 | 是（记为 wording） | quantification/completeness/wording/relevance |
| wording-04 | wording | 是 | 是（记为 wording） | quantification/completeness/wording/structure |

## 六、这批数据能得出什么结论

1. **检出率可用**：类型精确命中 95.8%，语义命中 95.8%。注入缺陷几乎都被模型以某种方式指出，说明诊断确实在做实质性检查，而不是随便打分。
2. **分数区分度可用且很强**：注入组平均 41.0，对照组平均 86.8，相差 45.8 分，且两组区间**完全不重叠**。
3. **误报率现在可用了**：按 severity=high 口径，对照误报率 **0.0%**（0/6），注入组检出 high 的比例 100.0%。注意这里修的是**评估口径**，不是模型行为——模型一直没变。
4. **仍要如实说明的局限**：对照简历上 100% 会出现 medium/low 的改进建议。这不代表模型准确率 100%，而是说明它面对优质简历时倾向于「给建议」而非「给通过」；若以「零 issue」为合格线，误报率就是 100%。两种口径都要报，别只挑好看的。

## 七、口径与局限

1. **合成简历不是真实简历**：缺陷刻意注入，比真实场景干净；真实简历缺陷更混合模糊，实际表现可能低于本结果。
2. **语义命中依赖人工规则**：`depth → structure + 关键词` 这类归并是主观的，所以对外只引用可自动复现的类型精确命中。
3. **每类 4 份**：单类粒度 25%，总体（24 份）更可信。
4. **6 份对照样本量偏小**：high 误报率 0/6 的 95% 置信上界约 39%，只能说「没观察到严重误报」，不能说「误报率确定为 0」。
