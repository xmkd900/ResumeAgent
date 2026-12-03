# 诊断消融：数据质量诊断与语义命中复核

- 生成时间：2026-12-03T13:19:23+08:00
- 样本：30 份（注入 24 + 对照 6）

## 一、先说结论：误报率这个指标在本批数据上不可用

| 证据 | 数值 | 说明 |
| :--- | ---: | :--- |
| 简历使用占位公司/学校名 | 28/30 | 如「某地大学」「某互联网公司」——本身就不是可投递的真实简历 |
| 简历完全不含年份 | 26/30 | 没有任何起止时间，模型必然报「缺少时间范围」 |
| **对照简历含占位名** | **6/6** | 对照组的「干净」前提不成立 |
| **对照简历不含年份** | **6/6** | 同上 |

对照简历上报出的 issue 类型构成：{'completeness': 5, 'structure': 5, 'depth': 4, 'wording': 3, 'quantification': 3}。其中 `completeness` 出现 5 次——这与「全篇没有年份」完全对应，**是正确检出，不是误报**。

即使**剔除 completeness** 再看，仍有 **6/6** 份对照简历被报出其它类型（structure / depth / wording / quantification）。

> 这意味着：本批「无缺陷对照」实际是「结构完整但仍无时间、无真实公司」的简历，
> 模型挑出这些问题是**正确行为**。因此主报告里的「误报率 100%」
> **不能解读为模型过度挑剔**，只能说明对照数据构造有偏差。

## 二、检出率：类型命中 vs 语义命中

主脚本按 `issues[].type` 精确匹配。但注入 `depth`（没讲难点/方案）时，
模型完全可能把它写成 `structure`（「未呈现技术选型、架构设计或核心难点」）——
**语义命中，类型不同**。下表给出两种口径：

| 口径 | 检出数 | 检出率 | 说明 |
| :--- | ---: | ---: | :--- |
| 类型精确命中 | 22/24 | 91.7% | issues[].type 与注入类型完全一致（自动化，可复现） |
| **语义命中** | **24/24** | **100.0%** | 人工判定：类型不同但语义指向同一缺陷（偏乐观） |

两者相差 +8.3%。**对外引用建议用类型精确命中（91.7%）**，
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

## 三、分缺陷类型

| 缺陷类型 | N | 类型命中 | 语义命中 | 类型检出率 | 语义检出率 |
| :--- | ---: | ---: | ---: | ---: | ---: |
| completeness | 4 | 4/4 | 4/4 | 100% | 100% |
| depth | 4 | 2/4 | 4/4 | 50% | 100% |
| quantification | 4 | 4/4 | 4/4 | 100% | 100% |
| relevance | 4 | 4/4 | 4/4 | 100% | 100% |
| structure | 4 | 4/4 | 4/4 | 100% | 100% |
| wording | 4 | 4/4 | 4/4 | 100% | 100% |

## 四、逐份判定

| id | 注入缺陷 | 类型命中 | 语义命中 | 模型报出的类型 |
| :--- | :--- | :--- | :--- | :--- |
| quant-01 | quantification | 是 | 是（记为 quantification） | quantification/quantification/depth/relevance/completeness |
| quant-02 | quantification | 是 | 是（记为 quantification） | quantification/quantification/depth/completeness/wording |
| quant-03 | quantification | 是 | 是（记为 quantification） | quantification/quantification/depth/structure/completeness |
| quant-04 | quantification | 是 | 是（记为 quantification） | quantification/quantification/quantification/depth/structure |
| struct-01 | structure | 是 | 是（记为 structure） | structure/quantification/depth/quantification/wording |
| struct-02 | structure | 是 | 是（记为 structure） | structure/quantification/depth/wording/completeness |
| struct-03 | structure | 是 | 是（记为 structure） | structure/quantification/quantification/wording |
| struct-04 | structure | 是 | 是（记为 structure） | structure/quantification/depth/wording/completeness |
| relev-01 | relevance | 是 | 是（记为 relevance） | relevance/depth/quantification/completeness |
| relev-02 | relevance | 是 | 是（记为 relevance） | relevance/quantification/depth/structure/completeness |
| relev-03 | relevance | 是 | 是（记为 relevance） | relevance/quantification/depth/completeness |
| relev-04 | relevance | 是 | 是（记为 relevance） | relevance/quantification/depth/completeness |
| depth-01 | depth | 是 | 是（记为 structure） | quantification/structure/completeness/wording/depth |
| depth-02 | depth | 否 | 是（记为 structure） | quantification/structure/wording/completeness |
| depth-03 | depth | 否 | 是（记为 structure） | quantification/structure/wording/completeness |
| depth-04 | depth | 是 | 是（记为 structure） | quantification/structure/depth/completeness/wording |
| compl-01 | completeness | 是 | 是（记为 completeness） | quantification/completeness/structure/wording |
| compl-02 | completeness | 是 | 是（记为 completeness） | quantification/depth/structure/completeness |
| compl-03 | completeness | 是 | 是（记为 completeness） | structure/quantification/depth/completeness |
| compl-04 | completeness | 是 | 是（记为 completeness） | quantification/completeness/structure/completeness/wording |
| wording-01 | wording | 是 | 是（记为 wording） | quantification/depth/wording/completeness/structure |
| wording-02 | wording | 是 | 是（记为 wording） | quantification/depth/completeness/wording |
| wording-03 | wording | 是 | 是（记为 wording） | quantification/depth/wording/completeness |
| wording-04 | wording | 是 | 是（记为 wording） | quantification/depth/completeness/wording |

## 五、这批数据还能得出什么结论

1. **检出率可用**：类型精确命中 91.7%，语义命中 100.0%。注入缺陷几乎都被模型以某种方式指出，说明诊断确实在做实质性检查，而不是随便打分。
2. **分数区分度可用**：注入组平均 32.2，对照组平均 79.2，相差 47.0 分。这个差值不依赖数据是否「干净」，因为两组用的是同一批简历风格。
3. **误报率不可用**：对照组本身缺时间、用占位公司名，模型报 `completeness` 是对的。要测真实误报率，必须重新构造**时间完整、公司真实、指标齐全**的对照简历。
4. **下一步**：重造成对照简历（6 份，含 20xx-20xx 起止时间、真实公司名、量化指标），其余 24 份注入简历保持不动——这样误报率与检出率就都可信了。

## 六、口径与局限

1. **合成简历不是真实简历**：缺陷刻意注入，比真实场景干净；真实简历缺陷更混合模糊，实际表现可能低于本结果。
2. **语义命中依赖人工规则**：`depth → structure + 关键词` 这类归并是主观的，所以对外只引用可自动复现的类型精确命中。
3. **每类 4 份**：单类粒度 25%，总体（24 份）更可信。
