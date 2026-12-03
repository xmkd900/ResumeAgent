# IntelliCareer 前端

Vue 3 + Vite + Element Plus + ECharts 实现，页面逻辑以仓库根目录 `ARCHITECTURE.md` 第五节「前端页面逻辑（定版）」为准。

## 运行

```bash
cd frontend
npm install
npm run dev        # http://localhost:5173
```

## 入口与导航

- `/welcome`：公开入口页，提供「登录」「注册新账号」按钮；已登录时显示「进入工作台」「切换账号」。
- `/`：未登录落到 `/welcome`，已登录落到 `/resume`。
- 登录 / 注册页左上角有「返回首页」；顶栏头像菜单提供「切换账号」（→ 登录页）与「退出登录」（→ 入口页）。

## 鉴权数据在哪

默认 `VITE_USE_MOCK=false`：登录、注册、`/auth/me` 全部请求真实后端，账号存在 MySQL 的 `user` 表，前端不保存任何账号数据。

若登录页出现「演示模式」黄色提示，说明当前是 `VITE_USE_MOCK=true`：账号只存在浏览器 localStorage，**数据库里的账号登不进去**，把该值改回 `false` 并重启前端即可。

本地后端需要三样都就绪，缺一个登录都会失败：

```bash
docker compose up -d          # MySQL 映射到宿主机 3307，库名 jdagent
uv run uvicorn app.main:app --app-dir src --host 127.0.0.1 --port 8000
```

- 根目录 `.env` 的 `DATABASE_URL` 必须是 `root:123456@localhost:3307/jdagent`（3306 是机器上另一个 MySQL 实例，与本项目无关）。
- 前端 `/api` 代理固定指向 `127.0.0.1:8000`，避免 `localhost` 解析到 IPv6 导致 ECONNREFUSED。
- 验证后端：`curl --noproxy '*' http://127.0.0.1:8000/docs` 返回 200。

### 演示模式（脱离后端看页面）

`.env.development` 里把 `VITE_USE_MOCK` 改为 `true`，重启前端。此时演示账号 `demo / demo1234` 可用，但它只存在于当前浏览器。

## 与后端的对接

接口前缀 `/api/v1`，开发环境由 Vite 代理到 `http://127.0.0.1:8000`（见 `vite.config.js`）。

```bash
# 后端启动
uv run uvicorn app.main:app --reload --app-dir src
```

登录 / 注册 / 鉴权校验在 `src/api/auth.js` 中对接：

| 动作 | 接口 | 说明 |
|---|---|---|
| 注册 | `POST /auth/register` | 用户名 3-32 位字母数字下划线，密码 4-10 位（与后端 Pydantic 约束一致） |
| 登录 | `POST /auth/login` | 返回 `access_token`，存 localStorage，后续请求带 `Authorization: Bearer <JWT>` |
| 鉴权自检 | `GET /auth/me` | 路由守卫首次进入时校验 token，401 自动登出并回跳登录页 |

## 目录

```
src/
├── api/            # axios 客户端（统一错误体、401 拦截）、鉴权接口、mock
├── components/     # SectionCard / PageHeader / ScoreRing / ChartBox / EmptyState
├── constants/      # 枚举 → 中文 label 映射、检索参数、调试台开关
├── layouts/        # AuthLayout（品牌侧 + 表单）、AppLayout（侧边栏 + 顶栏）
├── router/         # 路由表、鉴权守卫、guestOnly / requiresDev
├── stores/auth.js  # Pinia：token、用户、bootstrap、login / register / logout
├── styles/         # 设计令牌、全局样式、Element Plus 调校
└── views/
    ├── LandingView.vue  # 公开入口页（登录 / 注册入口）
    ├── auth/       # 登录、注册
    ├── diagnosis/  # ① 简历诊断
    ├── interview/  # ② 模拟面试
    ├── growth/     # ③ 成长闭环
    └── debug/      # ④ 检索调试台（工具页）
```

## 页面状态说明

- **简历诊断已接入真实接口**：`src/api/resumes.js` 对接上传、解析状态轮询、诊断、历史报告；接口字段与后端教程 `docs/tutorials/01-resume-diagnosis-backend.md` 保持一致。后端未配置 `LLM_API_KEY` 时会返回启发式诊断，页面照常可用。
- 模拟面试、成长闭环、检索调试仍为**版型实现**：数据为静态示例，交互只做前端状态演示。
- 检索调试台仅在开发环境或 `VITE_ENABLE_DEBUG=true` 时可见，路由级拦截，真实用户不可达（对应架构文档「工具页，真实用户不可见」）。
