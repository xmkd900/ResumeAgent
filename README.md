# IntelliCareer（JDAgent）

AI 面试备战工作台：上传简历 → 结构化诊断 → 由 Agent 驱动的模拟面试 → 薄弱点沉淀与间隔复习。

不是"套一层 prompt 的问答页"：面试官每一轮根据你的回答现场决定问什么、追多深、什么时候收尾，
判卷做到逐要点语义判定并可复算分数，整条链路的数字都能用命令重跑。

---

## 它解决什么

准备技术面试的人通常缺三样东西：不知道自己简历哪里有问题、没有人在压力下追问自己、
答错的知识点过两周又忘了。这个项目把三件事串成闭环：

```
简历诊断 ──→ 模拟面试（Agent 现场决策）──→ 薄弱点 ──→ 定向练习 ──→ 间隔复查
   ↑                                                              │
   └──────────────── 复查通过的缺口不再打扰 ──────────────────────┘
```

---

## 核心设计（这几条是与"普通 AI 面试页"的区别）

### 1. 不预生成整卷，每一轮现场决策

预生成会把题目顺序、数量、追问深度全变成常量，候选人拿到的是一份提前写好的问卷。
这里改为：面试官读完简历与 JD 后，**根据上一轮的回答**决定下一步动作
（`ask` 换话题 / `followup` 追一层 / `search_bank` 调题库 / `finish` 收尾）。

代码只保留护栏：题目预算上限、追问深度 ≤4、重复题拦截、一次只问一个问题。
决策时机从"还没有任何回答时"挪到"看到回答之后"，这是整个项目最关键的判断。

### 2. 可中断、可恢复的状态图

一轮问答被拆成显式节点，用 LangGraph 的 `interrupt()` 停在"等候选人作答"，
提交时用 `Command(resume=...)` 恢复：

```
START → load → (有回答? judge : await)
judge → director → (search → compose | persist | finish)
persist → await     # interrupt() 停在这里
await  → load       # 恢复后回到判卷
finish → END
```

**MySQL 是唯一事实源，checkpoint 只存执行位置**（Redis，7 天 TTL）。
进程重启/刷新页面都能接着答；checkpoint 丢了就退化成"带 answer 的初始状态"，不阻塞使用。

### 3. 判卷：语义归模型，算术归代码

模型不做"对关键词"，而是对每条期望要点给出 `covered / partial / missing` 与原文引用；
代码按编号聚合、校验引用能否在回答中定位，再折算分数。**分数可复算，模型只负责看证据。**

关键一条：**要点覆盖是档位的下限**。最初档位只由五维总分切，覆盖仅占 25/100，
于是"要点全中但讲得平淡 → 77 分 → partial"。改成覆盖 ≥80% 至少 good 之后，
三批独立数据同时提升（见下方评估）。

### 4. 题库是工具，不是脚本

题库（577 道，含 rubric 与追问链）是主数据，Qdrant 只是可丢弃的派生索引。
面试官可以完全不查题库（按简历现场提问），也可以主动检索。检索只在模型决定调用时发生，
所以不会出现"按题库顺序念题"。

### 5. 长期记忆：缺口修复 + SM-2 间隔复查

面试收尾时把得分低的题按能力项沉淀为薄弱点（同题再犯只累加复发），
按"严重度 × 复发"排序；补一句 → 间隔复习（1 天起、上限 30 天）→ 通过才真正掌握。
**已修复但未到期的条目不催你，但始终保留"再练一次"的入口。**

---

## 技术栈

| 层 | 选型 |
|---|---|
| 后端 | FastAPI + Pydantic v2 + SQLAlchemy 2 |
| 编排 | LangGraph（StateGraph + interrupt + Redis checkpointer） |
| 存储 | MySQL 8（事实源）/ Redis 8（checkpoint、缓存、限流）/ Qdrant（向量索引） |
| 模型 | 任意 OpenAI 兼容端点（默认 DeepSeek）；embedding 支持本地 fastembed 或云端 |
| 前端 | Vue 3 + Vite + Element Plus + ECharts |
| 工程 | uv + ruff + pytest（203 项） |

**为什么用 LangGraph 而不是 AgentExecutor**：本项目的三处核心逻辑本就是状态图
（追问树有状态可中断、诊断有重试边、收尾是子图）。只用 StateGraph + checkpointer + interrupt，
不用 `create_react_agent` / `RetrievalQA`——检索名次与分数是评估口径，必须自己控。

---

## 可观测与成本

每次模型调用落一条 `llm_call_log`（场景 / token / 成本 / 延迟 / 缓存命中 / 失败分类），
**只记计数不记 prompt 与回答正文**（简历与回答是 PII）。

- **精确缓存**：全量 prompt 哈希为 key，命中即返回、成本记 0
- **预算熔断**：按当日调用聚合，超过 `LLM_DAILY_BUDGET_YUAN` 拒绝新调用
- **限流**：Redis 分钟滑窗，Redis 不可用时放行（不让限流成为单点）
- **幂等**：回答接口支持 `Idempotency-Key`，重复提交回放首次结果，不重复扣费
- **乐观锁**：`interview_session.version`，旧标签页提交返回 409

---

## 快速开始

### 方式一：一条命令全起来（含后端）

```bash
cp .env.example .env        # 填入 LLM_API_KEY（留空也能启动，只是诊断会 503）
docker compose up -d --build
curl http://127.0.0.1:8000/health
```

compose 会起 MySQL / Redis / Qdrant / app 四个容器，app 启动前自动执行 `alembic upgrade head`。
前端仍单独跑：

```bash
cd frontend && npm install && npm run dev   # http://127.0.0.1:5173
```

### 方式二：本地开发（推荐改代码时用）

```bash
# 1) 只起基础设施（MySQL 3307 / Redis 6380 / Qdrant 6334）
docker compose up -d mysql redis qdrant

# 2) 后端
uv sync
uv run alembic upgrade head
uv run python scripts/seed_interview_questions.py   # 导入 577 道题（幂等）
uv run python scripts/index_questions.py --rebuild  # 建向量索引（可选）
uv run uvicorn app.main:app --app-dir src --host 127.0.0.1 --port 8000

# 3) 前端
cd frontend && npm install && npm run dev
```

`.env` 最小配置（根目录，完整项见 `.env.example`）：

```env
DATABASE_URL=mysql+pymysql://root:123456@localhost:3307/jdagent?charset=utf8mb4
LLM_API_KEY=
LLM_BASE_URL=https://api.deepseek.com
LLM_MODEL=deepseek-chat
```

`LLM_API_KEY` 留空时诊断接口直接返回 503，**不会降级生成假报告**。
仅本地测试可用 `LLM_MOCK=true` 走启发式，该模式不作为线上兜底。

> `.env` 与 `src/uploads/` 已 gitignore——简历属于 PII，不要提交，也不会打进镜像。

---

## API

29 个端点，统一前缀 `/api/v1`：

| 模块 | 端点 |
|---|---|
| 鉴权 | `POST /auth/register`、`POST /auth/login`、`GET /auth/me` |
| 简历 | `POST /resumes/upload`、`GET /resumes`、`GET /resumes/{id}`、`POST /resumes/{id}/reparse`、`POST /resumes/{id}/claims/extract`、`GET /resumes/{id}/claims`、`POST /resumes/{id}/diagnose`、`GET /resumes/{id}/reports` |
| 面试 | `POST /interviews`、`GET /interviews`、`GET /interviews/{id}`、`POST /interviews/{id}/answer`、`POST /interviews/{id}/answer/stream`（SSE）、`POST /interviews/{id}/next-question/stream`、`POST /interviews/{id}/pause`、`POST /interviews/{id}/resume`、`POST /interviews/{id}/finish`、`POST /interviews/{id}/abort` |
| 成长 | `GET /weak-points`、`GET /weak-points/queue`、`GET /weak-points/{id}/gap`、`POST /weak-points/{id}/fix`、`POST /weak-points/{id}/review`、`POST /weak-points/{id}/practice`、`GET /weak-points/{id}/exercises`、`POST /weak-points/{id}/resolve` |

约定：错误体统一 `{"detail": "..."}`；LLM 未配置返回 503、上游失败 502；
除 `/auth/*` 与 `/health` 外，所有按 id 访问都校验 `user_id` 归属（防 IDOR）。

---

## 评估

`eval/` 九条线，所有数字都能重跑，产物在 `eval/results/`。
完整口径与结论见 **[EVAL.md](EVAL.md)**。

```bash
uv run python -m eval.run_all --with-judge   # 检索 + 判卷 + 行为 + 成本
uv run python -m eval.run_holdout            # held-out 独立验证
uv run python -m eval.run_length_bias        # 长度受控对照
```

几个关键结果（口径见 EVAL.md，勿脱离上下文引用）：

| 项目 | 数字 |
|---|---|
| 检索（577 题 / 93 条金标） | BM25F Recall@5 **0.676**；纯向量 0.572（配对检验 **p=0.005**）；等权 RRF 0.646，与 BM25F **分不出高下**（p=0.304，34 条打平）→ 保留更简单的纯 BM25F |
| 判卷一致性 | 合并 58 条标注：**相邻档 100%、判反 0 条**；严格三分类 69.0%（§2.7 上限分析：口径矛盾所致，不再调参） |
| 判卷稳定性 | 同题重复判 3 次组内标准差 **1.71** 分；温度 0 重判自一致 93.3% |
| 诊断消融 | 24 份注入简历：类型检出率 **95.8%**；注入 40.5 分 vs 对照 85.8 分，**区间完全不重叠**（9–62 vs 83–88） |
| 端到端实跑 | 5 轮面试 → 17 次调用 / 约 3.7 万 token / 单轮 P95 11.1s / 约 ¥0.025 |
| 长度效应 | 同内容加长后反而 **降 5.3–6.2 分**（5/5 同向，p=0.031） |

**这条线上推翻过自己四次**：先证伪"分数在奖励篇幅"，再发现"88 分偏宽"是旧版数据假象
（30 条盲标里 26 条是历史记录），再发现**连 86.7% 这个数也不可靠**——它含 3 条因上游限流
被静默丢弃的样本。最后（12-03 晚）连"诊断误报率不可用"这个结论也被推翻：
把 6 份对照简历重造成真实公司名 + 起止年月后，误报率仍是 100%——说明问题不在数据，
而在**评估口径**（把"对优质简历的可选建议"算成了误报）。按 severity 口径重算，误报率 0/6。

**判卷这部分停在这里**：§2.7 用 58 条样本做了上限分析，多数类上限只有 84.5%，卡点是
**同一个覆盖度下人工标了不同档**（覆盖 0.00 时，一套标 bad、另一套标 partial）。
再加样本、再调阈值都过不了这条线，所以停止为提高一致率改代码。

---

## 测试与 CI

```bash
uv run pytest -q                              # 221 passed（SQLite 内存库，不需 Docker）
uv run ruff check src tests eval
uv run alembic check                          # 期望 No new upgrade operations
cd frontend && npm run build
```

CI 在 `.github/workflows/ci.yml`：后端跑 lint + 221 个测试 + 迁移可生成，
前端跑 `npm run build`。测试用内存库与内存 checkpointer，**不依赖 Docker 或真实模型**，
因此在 GitHub 免费 runner 上可直接跑通。

---

## 当前限制（如实记录）

- **判卷边界样本仍会错**：覆盖 0.8–0.9 区间的回答档位不稳，与人工 good/partial 判断有分歧；
  合并 58 条上相邻档全部正确、判反 0 条，但严格三分类只有 69.0%（§2.7 给出了上限分析）
- **一致率的天花板来自标注口径**：同一个覆盖度下两套标注给了不同档，任何规则都对不齐；
  继续提升需要重写 partial 的判定标准并整套重标，不是改代码能解决的
- **诊断对照仅 6 份**：`severity=high` 误报率 0/6 的 95% 置信上界约 39%，
  只能说"没观察到严重误报"，不能说确定为零；对照简历 100% 会出 medium/low 建议
- **单标注者**：一致率是与作者个人判断对齐，无双人标注，因此没有 inter-annotator agreement
- **延迟**：单轮 P95 11.1s，瓶颈在一轮 2–4 次模型调用
- **未做**：诊断消融（缺陷注入合成简历）、多面试官子图

---

## 目录结构

```
src/app/
  api/v1/          鉴权、简历、面试、成长四组路由
  services/
    interview_graph.py    状态图：节点、条件边、interrupt、checkpointer
    interview_engine.py   单轮业务：去重、物化、建 turn、覆盖统计、收尾
    interview_director.py 面试官：背景快照、每轮决策、追问、题库挑选
    interview_judge.py    判卷：逐要点语义判定 + 代码聚合
    interview_context.py  题库检索：BM25F + 覆盖率阈值 + 向量补位
    growth.py             成长闭环：沉淀、队列、修复、SM-2 复查
  observability/   调用日志、成本、预算、缓存
  models/          13 张业务表
frontend/src/      四页：简历诊断 / 模拟面试 / 成长闭环（+ 登录注册）
eval/              九条评估线 + 金标数据 + 结果产物
scripts/           种子导入、索引重建、回填
```

数据库 13 张业务表（+ alembic_version），alembic head `a1b2c3d4e5f6`。
