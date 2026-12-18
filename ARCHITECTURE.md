# 架构说明

本文只描述**当前已实现的状态**，不含版本演进史。
判断某功能是否完成，以本文与 `README.md` 为准。

---

## 一、总体结构

```
前端 Vue3（三页工作台）──HTTP/SSE──> FastAPI
                        │
        ┌───────────────┼────────────────┐
        ▼               ▼                ▼
   简历解析管线      Agent 编排层       检索层
  (PDF/DOCX→分节)  (LangGraph 状态图)  (BM25F + 向量补位)
        │               │                │
        └───────> MySQL 8 <───────> Qdrant
                    │
              Redis 8（checkpoint / 缓存 / 限流）
```

**真相源边界**：MySQL 存全部业务事实（题目、答案、判卷、报告）；
Qdrant 是可丢弃的派生索引，挂了能全量重建；Redis 只放热数据（checkpoint、缓存、计数）。

---

## 二、四条数据流

### 流 1：简历诊断

上传 PDF/DOCX → 异步解析（CPU 密集部分 `run_in_executor`）→ 文本分节 → 抽取结构化 claim
→ 诊断图：简历文本 + 内置 rubric（+ 可选 JD）→ 按维度评分 → 结构化输出（JSON Schema + Pydantic 校验，
失败重试一次）→ 报告落库（含 trace 与 `prompt_version`）。

**失败语义**：未配置 key 返回 503；上游失败返回 502；任何失败都不写 `diagnosis_report`。
解析失败可用原文件重试（`POST /resumes/{id}/reparse`）。

### 流 2：模拟面试（Agent 驱动）

建会话时冻结**背景快照**（`briefing`：JD 能力项、简历 claims、题库能力分布）与**预算**
（`max_questions` 默认 12，`min_questions` 仅作软下限），并写开场问题。

每一轮回答后的循环：

```text
judge(问题, 要点, 回答) → score / verdict / 命中点 / 缺口 / followup_hint
        ↓
director(背景快照 + 全部 turn + 预算 + 已覆盖能力) → 一个动作
        ├─ ask          换话题（锚定 claim / JD）
        ├─ followup     就上一轮再追一层（同 competency，depth+1）
        ├─ search_bank  调题库工具：结构化过滤 + BM25 召回 5 条 → 二次挑选改写
        └─ finish       收尾（覆盖足够 / 问透 / 预算用尽）
        ↓
代码护栏：预算上限、追问深度 ≤4、题目去重、复合问句打回、一题未答不得出新题
        ↓
写入 interview_turn（含 rationale、expected_points、rubric、question_id/claim_id）
```

**图结构**（`services/interview_graph.py`）：

```text
START → load → (有回答? judge : await)
judge → director → (search → compose | persist | finish)
persist → await          # interrupt() 停在这里
await  → load            # Command(resume=answer) 恢复
finish → END
```

两条硬约束：

1. `interrupt()` 恢复时所在节点会**从头重跑**，因此 `await` 节点内不能有副作用；
2. 没有可续跑 checkpoint 时退化为"带 answer 的初始状态"，不阻塞用户。

### 流 3：题库检索

结构化过滤（domain / competency / difficulty / exclude）→ BM25F 打分（字段加权词频，
不是拼接字符串）→ 查询词覆盖率阈值过滤 → 无结果时用向量补位。

**为什么向量只补位、不参与排序**：372 题金标实测，等权 RRF 让归一化 Recall@5
从 0.843 掉到 0.776（语义模型对术语密集的技术题区分度不足），但纯向量在口语化查询上更好
（0.192 → 0.208）。所以只在 BM25 无结果时调用，金标不降、口语提升。
详见 `EVAL.md`。

### 流 4：成长闭环

面试收尾时把得分 <60 的题按能力项沉淀为 `weak_point`（同题再犯累加复发，不新建行）
→ 按「严重度 × 复发」排序 → 补一句（只判这一条）→ SM-2 间隔复查（1 天起、上限 30 天）
→ 通过推进 stage，失败回到 `open`。

状态机：`open → fixed → resolved`。`next_review_at` 决定"今天要不要复查"；
**已修复未到期的条目不催你，但始终保留"再练一次"的入口**（`queue.scheduled`）。

---

## 三、判卷契约

这是项目里最需要说清楚的一部分。

### 3.1 分工

**语义归模型，算术归代码。**

- 模型只做一件事：对每条期望要点给 `covered / partial / missing` + 原文引用；
- 代码做聚合：校验引用能否在回答中定位（`locate_quote`），折算五维分数，判档位。

**禁止**任何"要点文本 vs 回答文本"的字符串匹配——那正是"换个说法就判没答到"的根因。

### 3.2 五个维度与档位

| 维度 | 满分 | 判据 |
|---|---|---|
| coverage 要点覆盖 | 25 | `(covered + 0.5×partial) / 要点数`，再折算 `25×(0.4+0.6×ratio)` |
| specificity 具体程度 | 25 | 可核对细节：角色、数量级、时间、工具版本、报错现象 |
| reasoning 推理深度 | 25 | 因果、取舍、边界、怎么验证 |
| authenticity 依据充分 | 15 | 项目事实、数据、原理推导 |
| clarity 表达结构 | 10 | 结论先行、分层清楚、无矛盾；**口语化不扣分** |

**档位 = 总分切 + 覆盖下限**：

```python
score >= 80 → good；score >= 60 → partial；否则 bad
若覆盖 ≥0.80 → 至少 good
若覆盖 ≥0.20 且当前为 bad → 至少 partial
```

覆盖下限只抬不降，不封上限。**为什么需要它**：档位原先只由总分切（覆盖仅占 25/100），
于是"要点全中但讲得平淡 → 77 分 → partial"，与人工"看答到没有"的判断口径不一致。
加上下限后，三批独立数据同时提升（30 条真实重判 76.7%→86.7%、held-out 53.6%→75.0%、
受控校准 63.6%→81.8%）。

### 3.3 封顶规则

只留给真正硬的情况：一条要点都没答到（35）、引用全部无法定位（70）、
承认不会（36）、前后矛盾 major（40）/ minor（74）、回答过短（40）、
检测到指令注入（40）。

**不再**因为口头语（"好像/大概/我记得"）扣分——那是正常说话方式。

### 3.4 防注入

三层：prompt 声明 `<answer>` 是不可信输入 → 输出侧结构化约束 → 代码层正则检测
（命中"给满分/忽略指令/已通过审核"等模式即封顶 40）。

---

## 四、可观测与成本

每次模型调用写一条 `llm_call_log`：场景、模型、token、成本、延迟、缓存命中、失败分类。
**不记 prompt 与回答正文**（PII）。

- **精确缓存**：`sha256(模型+采样参数+全量 messages)`，命中成本记 0；
- **预算熔断**：按当日聚合，超过阈值拒绝新调用；
- **限流**：Redis 分钟滑窗，Redis 不可用时放行；
- **幂等**：`Idempotency-Key`，重复提交回放首次结果；
- **乐观锁**：`interview_session.version`，冲突返回 409。

模型调用通过 ContextVar 绑定 `user_id / session_id / scene`，
SSE 生成器按"每次 next()"绑上下文，避免跨线程丢失。

---

## 五、数据库（13 张业务表 + 1 张迁移表）

| 分组 | 表 |
|---|---|
| 鉴权 | `user` |
| 简历 | `resume`、`resume_claim`、`diagnosis_report` |
| 面试 | `interview_session`、`interview_turn`、`interview_question` |
| 成长 | `weak_point`、`weak_point_practice` |
| 知识库 | `kb_document`、`kb_chunk` |
| 可观测 | `llm_call_log`、`idempotency_key` |
| 迁移 | `alembic_version` |

几条设计决策：

1. **报告类大 JSON 不拆子表**：整体读写、随 prompt 版本演进、评估要整份比对；
2. **`prompt_version` + `model` 落库**：评估归因的数据基础；
3. **`weak_point` 挂 user 不挂 resume**：简历会过时，知识盲区是人的属性；
4. **`interview_question` 独立成表**：题库可编辑维护，会话只存快照保证历史可复现；
5. **`interview_turn.review_weak_point_id` 故意不加外键**：会与 `weak_point.source_turn_id` 循环依赖。

---

## 六、前端

三页工作台 + 登录注册：

| 页面 | 职责 |
|---|---|
| 简历诊断 | 上传、分节预览、维度雷达、问题列表与改写建议、历史报告 |
| 模拟面试 | 建会话、逐轮问答（SSE 节点进度）、暂停/恢复、语音输入、收尾评估 |
| 成长闭环 | 今日队列、缺口卡、掌握进度、补一句/变体复查抽屉 |

**信息架构原则**：按用户任务分页，不按系统能力；用户要结果和依据，不要过程；
引擎中间状态只进日志，不破坏面试沉浸感。

成长页的布局取舍：缺口卡是"要看懂缺什么"的主栏（宽），队列只是选择器（窄）；
抽屉里"要答什么"永远排在最上面，候选题收进可折叠区。

---

## 七、工程约束（改代码前先读）

1. **不要重新引入 `question_plan` / 固定题数 / 固定追问深度**（ADR-003 记录了原因）；
2. **图节点不缓存业务数据**，全部回 MySQL 读；checkpoint 不写业务字段；
3. **判卷与决策必须分开**：判卷只看题目与回答，决策看全局覆盖；混在一起会编造缺口；
4. **`persist_node` 遇到未作答的 turn 必须原题返回**，不要删这个护栏（历史上同一题被问过两遍）；
5. **检索文档不含 `expected_points`**（评分标准会污染长度归一化）；
6. **结构化过滤失败必须显式暴露**（`SearchOutcome.degraded / competency_missed / difficulty_missed`），
   不许静默回退；
7. **知识库不参与判卷**：`kb_chunk` 只用于讲解，判卷标准只在题库的 `expected_points` / `rubric`；
8. **总分只由 `aggregate_score` 算**（能力项加权 + must 门槛 + 未作答封顶），不要在别处再写一套平均分。

---

## 八、测试与验证

```bash
uv run pytest -q                              # 221 passed
uv run ruff check src tests eval
uv run alembic check
cd frontend && npm run build
```

测试用 SQLite 内存库 + 内存 checkpointer（`tests/conftest.py`），不依赖 Docker 与真实模型。
改判卷 prompt 或检索参数后，除单测外必须跑 `eval/` 对应脚本并贴出 diff 结论。
