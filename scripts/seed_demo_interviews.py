"""生成有参考价值的历史面试数据（演示账号）。

用法：
    uv run python scripts/seed_demo_interviews.py --dry-run
    uv run python scripts/seed_demo_interviews.py                    # 写入 demo 账号
    uv run python scripts/seed_demo_interviews.py --user 你的用户名    # 写到已有账号
    uv run python scripts/seed_demo_interviews.py --reset            # 先清理该账号的历史数据

设计要点：
- 判卷结果按 v1.10 的结构构造（逐要点 covered/partial/missing + 原文引用），
  保证与线上口径一致，前端能正常渲染；
- 总分由 `aggregate_score` 计算，不手写；
- 薄弱点由 `growth.sync_from_interview` 生成，沿用线上筛选规则（<60、去重、每场 ≤3）；
- 部分薄弱点推进到 fixed / resolved 并补练习记录，让今日队列与已掌握列表都有内容。
("""

from __future__ import annotations

import argparse
import random
import sys
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import delete, select

from app.core.security import hash_password
from app.db.session import SessionLocal
from app.models import (
    DiagnosisReport,
    InterviewSession,
    InterviewTurn,
    Resume,
    ResumeClaim,
    User,
    WeakPoint,
    WeakPointPractice,
)
from app.services import growth
from app.services.interview_engine import aggregate_score

DEMO_USERNAME = "demo"
DEMO_PASSWORD = "demo123456"
DEMO_DISPLAY = "演示候选人"

# 每场：岗位、领域、距今多少天、JD 要点、轮次（能力项、题目、答案、三档判定、分数）
# 判定用字符串：C=covered P=partial M=missing
SCENARIOS: list[dict[str, Any]] = [
    {
        "position": "后端开发",
        "domain": "backend",
        "days_ago": 34,
        "jd": ["熟悉 MySQL 索引与事务", "有 Redis 缓存使用经验", "了解消息队列"],
        "must": ["MySQL索引", "缓存一致性"],
        "turns": [
            (
                "项目架构",
                "挑一个你最有代表性的后端项目，讲讲整体架构和你负责的部分。",
                "我负责的是一个订单履约系统，整体是 Spring Cloud 的多服务结构，"
                "我主要负责订单状态机和履约调度这两块。订单状态用状态机收口，"
                "避免各处随手改状态；调度用定时任务扫描待履约单子，按仓库拆分排队。"
                "上线后订单状态错乱的问题基本没有了。",
                "CCC",
                86,
            ),
            (
                "索引结构",
                "为什么 InnoDB 用 B+ 树而不是 B 树或哈希索引？",
                "因为 B+ 树非叶子节点只存键，扇出更大，树更矮，磁盘 IO 更少；"
                "叶子节点之间还有链表，范围查询可以顺序扫。哈希只适合等值查询，"
                "没法做范围和排序。B 树每个节点都存数据，同样高度能放的键更少。",
                "CCC",
                92,
            ),
            (
                "事务隔离",
                "MySQL 的四种隔离级别分别解决了什么问题？InnoDB 默认是哪一级？",
                "读未提交、读已提交、可重复读、串行化。RC 解决脏读，RR 解决不可重复读，"
                "串行化解决幻读。InnoDB 默认是 RR。",
                "CPM",
                58,
            ),
            (
                "缓存一致性",
                "数据库和 Redis 缓存如何保证一致性？先删缓存还是先更新数据库？",
                "一般是先更新数据库再删缓存，因为先删缓存的话，"
                "中间有读请求会把旧值又写回缓存。删缓存失败要有兜底，"
                "可以加延迟双删或者用消息补偿。我们项目里还加了过期时间兜底。",
                "CCC",
                84,
            ),
            (
                "消息队列",
                "如何保证消息不丢、不重复消费？消费失败怎么处理？",
                "生产端要确认 broker 收到了，消费端手动 ack。"
                "重复消费用业务唯一键做幂等，失败就重试，重试几次还不行进死信队列人工处理。",
                "CCP",
                72,
            ),
            (
                "问题排查",
                "讲一个你排查过的最难的线上问题，定位过程和根因是什么？",
                "有一次下单接口偶发超时。我先看监控，发现只有大商户下单慢，"
                "再抓链路发现卡在库存扣减。最后定位是库存表的行锁等待，"
                "因为有个批量任务在跑长事务。把批量任务拆小批之后就好了。",
                "CCC",
                88,
            ),
        ],
    },
    {
        "position": "后端开发",
        "domain": "backend",
        "days_ago": 27,
        "jd": ["熟悉 MySQL 索引与事务", "有 Redis 缓存使用经验", "了解消息队列"],
        "must": ["MySQL索引", "缓存一致性"],
        "turns": [
            (
                "联合索引",
                "联合索引的最左前缀原则是什么？哪些情况会导致索引失效？",
                "最左前缀就是从最左边的列开始连续匹配。"
                "如果跳过第一列直接用后面几列，就用不上这个索引。"
                "失效的情况还有对列做函数运算、隐式类型转换、like 以通配符开头。",
                "CCC",
                85,
            ),
            (
                "事务隔离",
                "MySQL 的四种隔离级别分别解决了什么问题？InnoDB 默认是哪一级？",
                "四种是读未提交、读已提交、可重复读、串行化。"
                "默认是 RR，可重复读。",
                "CPP",
                45,
            ),
            (
                "缓存异常",
                "缓存穿透、击穿、雪崩分别是什么？你各自会怎么处理？",
                "穿透是查不存在的数据，用布隆过滤器或者缓存空值；"
                "击穿是热点 key 失效，用互斥重建；雪崩是大量 key 同时失效，"
                "给过期时间加随机值，再做多级缓存。",
                "CCC",
                88,
            ),
            (
                "分布式锁",
                "用 Redis 实现分布式锁要注意哪些问题？如何避免误删别人的锁？",
                "要注意过期时间、释放时校验持有者、续期。"
                "误删的问题可以在 value 里放唯一标识，删除前比对一下。",
                "CPP",
                62,
            ),
            (
                "幂等",
                "支付回调可能重复到达，你会如何设计幂等？",
                "用订单号加操作类型做唯一键，先插去重表再执行业务，"
                "插入冲突就直接返回成功。也可以用状态机，只有待支付状态才允许推进。",
                "CCC",
                86,
            ),
            (
                "线程池",
                "线程池的核心参数有哪些？任务提交后线程池的处理顺序是什么？",
                "核心线程数、最大线程数、队列、空闲时间、拒绝策略。"
                "先看核心线程满没满，没满就新建；满了进队列；队列满了再扩到最大线程数；"
                "再满就拒绝。",
                "CCC",
                80,
            ),
        ],
    },
    {
        "position": "后端开发",
        "domain": "backend",
        "days_ago": 19,
        "jd": ["熟悉 MySQL 索引与事务", "有 Redis 缓存使用经验", "了解消息队列"],
        "must": ["MySQL索引", "缓存一致性"],
        "turns": [
            (
                "慢查询优化",
                "一条 SQL 突然变慢，你会如何用 explain 和监控定位？",
                "先看慢查询日志确认是这条，再用 explain 看 type 和 rows。"
                "如果是全表扫描就看是不是索引没走或者数据量涨了。"
                "我们上次是统计信息过期，优化器选错了索引，analyze table 之后恢复。",
                "CCC",
                87,
            ),
            (
                "事务隔离",
                "MySQL 的四种隔离级别分别解决了什么问题？InnoDB 默认是哪一级？",
                "读未提交、读已提交、可重复读、串行化。"
                "用来解决脏读、不可重复读、幻读。默认是可重复读。",
                "CPM",
                55,
            ),
            (
                "缓存一致性",
                "先更新数据库再删缓存，仍然读到旧值。可能的原因和兜底方案是什么？",
                "可能是删除缓存失败了，也可能是并发下读请求把旧值写回去了。"
                "兜底可以延迟双删，或者订阅 binlog 异步删缓存，再给缓存加个短过期时间。",
                "CCC",
                83,
            ),
            (
                "分布式事务",
                "跨服务下单扣库存，如何保证最终一致？TCC、消息、Saga 怎么选？",
                "可以考虑最终一致，用消息队列。TCC 需要业务改造，侵入比较大。"
                "Saga 适合长流程。我们当时选的是本地消息表加定时补偿。",
                "CCP",
                70,
            ),
            (
                "限流",
                "接口限流有哪些常见算法？固定窗口和滑动窗口各有什么问题？",
                "固定窗口、滑动窗口、令牌桶、漏桶。"
                "固定窗口有临界问题，两个窗口边界会放过两倍流量。"
                "滑动窗口能缓解，但实现复杂些。",
                "CCC",
                82,
            ),
            (
                "线上事故",
                "你经历过一次线上事故吗？你当时做了什么，事后如何改进？",
                "有一次发布后接口错误率涨到 20%。我先回滚，"
                "然后看日志是配置项漏了。事后加了配置校验和灰度发布。",
                "CPP",
                68,
            ),
        ],
    },
    {
        "position": "后端开发",
        "domain": "backend",
        "days_ago": 9,
        "jd": ["熟悉 MySQL 索引与事务", "有 Redis 缓存使用经验", "了解消息队列"],
        "must": ["MySQL索引", "缓存一致性"],
        "turns": [
            (
                "索引结构",
                "为什么 InnoDB 用 B+ 树而不是 B 树或哈希索引？",
                "B+ 树非叶子只存索引键，扇出大、树矮、IO 少，叶子有链表方便范围查询。"
                "哈希只能等值，不能范围和排序。",
                "CCC",
                90,
            ),
            (
                "事务隔离",
                "MySQL 的四种隔离级别分别解决了什么问题？InnoDB 默认是哪一级？",
                "有读未提交、读已提交、可重复读和串行化。默认是 RR。"
                "解决的问题分别是脏读、不可重复读、幻读。",
                "CPC",
                60,
            ),
            (
                "缓存一致性",
                "数据库和 Redis 缓存如何保证一致性？先删缓存还是先更新数据库？",
                "先更新库再删缓存。因为先删缓存的话并发读会把旧值回填。"
                "还要处理删失败的情况，可以延迟双删或走消息补偿，再配过期时间兜底。",
                "CCC",
                85,
            ),
            (
                "热 key",
                "发现一个 Redis 热 key 把单分片打满，你会怎么处理？",
                "先做本地缓存挡住大部分读，再把 key 拆成多个副本分散到不同分片，"
                "入口加限流防止打穿。",
                "CPP",
                66,
            ),
            (
                "幂等",
                "消息至少投递一次，消费端怎么做幂等才可靠？",
                "用业务唯一键建唯一索引，或者用去重表。"
                "先写去重标记再执行业务，冲突就直接返回。不要先查再写，那个不原子。",
                "CCC",
                88,
            ),
            (
                "性能优化",
                "你做过的性能优化，优化前后的指标是多少？如何证明是你的改动带来的？",
                "接口从 500ms 降到 120ms。压测条件一致，看的是 P95。"
                "主要是把 20 次单条查询改成批量查询，链路追踪里那段 span 从 380ms 降到 60ms。",
                "CCC",
                84,
            ),
        ],
    },
    {
        "position": "前端开发",
        "domain": "frontend",
        "days_ago": 31,
        "jd": ["熟悉 Vue3 与工程化", "有性能优化经验", "了解前端监控"],
        "must": ["响应式原理", "性能优化"],
        "turns": [
            (
                "项目架构",
                "讲一个你负责的前端项目，目录结构、状态管理和接口层是怎么设计的？",
                "是一个运营后台。目录按业务域分，api 层统一封装请求和错误处理，"
                "状态用 Pinia 按模块拆，只有跨页面共享的才放 store，页面内的状态留在组件里。",
                "CCC",
                85,
            ),
            (
                "响应式原理",
                "Vue3 的响应式原理是什么？和 Vue2 的 Object.defineProperty 相比有什么不同？",
                "Vue3 用 Proxy 代理整个对象，可以监听新增属性和数组索引。"
                "Vue2 是递归 defineProperty，新增属性要用 $set。",
                "CPM",
                62,
            ),
            (
                "渲染机制",
                "虚拟 DOM 是什么？React 的 diff 为什么会比传统树 diff 快？",
                "虚拟 DOM 是 JS 对象描述真实结构。diff 只做同层比较，"
                "配合 key 复用节点，把复杂度从 O(n^3) 降到 O(n)。",
                "CCC",
                86,
            ),
            (
                "事件循环",
                "浏览器的事件循环是怎么工作的？宏任务和微任务的执行顺序是什么？",
                "先执行同步代码，然后清空微任务队列，再取一个宏任务，"
                "再清微任务，这样循环。Promise 是微任务，setTimeout 是宏任务。",
                "CCC",
                88,
            ),
            (
                "性能优化",
                "你做过的前端性能优化，前后指标是多少？怎么证明是你的改动带来的？",
                "首屏从 3.2 秒降到 1.4 秒，用的是 Lighthouse 加线上 RUM，看 P75。"
                "做了路由拆包、图片懒加载和依赖按需引入。"
                "改完观察了两周，指标稳定在 1.4 左右。",
                "CCC",
                90,
            ),
            (
                "监控",
                "前端线上白屏，你会如何监控、定位和止损？",
                "白屏监控可以用骨架屏探测或者关键 DOM 节点检查，"
                "上报时带上版本和资源加载失败信息。定位先看是不是发版引起的，"
                "止损就是回滚。",
                "CCP",
                74,
            ),
        ],
    },
    {
        "position": "前端开发",
        "domain": "frontend",
        "days_ago": 23,
        "jd": ["熟悉 Vue3 与工程化", "有性能优化经验", "了解前端监控"],
        "must": ["响应式原理", "性能优化"],
        "turns": [
            (
                "闭包",
                "什么是闭包？它解决了什么问题，又可能带来什么风险？",
                "闭包是函数能访问定义时作用域的变量。可以做私有变量、防抖节流。"
                "风险是变量一直不释放，可能内存泄漏。",
                "CCC",
                82,
            ),
            (
                "响应式原理",
                "Vue3 的响应式原理是什么？和 Vue2 的 Object.defineProperty 相比有什么不同？",
                "用 Proxy 做的，能代理整个对象，所以新增属性也能监听到。",
                "CPP",
                42,
            ),
            (
                "组件通信",
                "Vue3 中父子组件、跨层级组件分别怎么做通信？",
                "父子用 props 和 emit，跨层级用 provide/inject，"
                "复杂的用 Pinia。",
                "CPP",
                64,
            ),
            (
                "构建工具",
                "Vite 和 Webpack 的构建原理有什么不同？为什么 Vite 开发启动更快？",
                "Vite 开发时不打包，用浏览器原生 ESM 按需加载，"
                "依赖用 esbuild 预构建，所以启动快。Webpack 要先打包整个图。"
                "生产环境 Vite 用 Rollup 打包。",
                "CCC",
                89,
            ),
            (
                "性能优化",
                "首屏加载慢，你会怎么做代码分割和懒加载？",
                "路由级用动态 import 拆包，组件级用异步组件，"
                "高频路由做 prefetch，再配个骨架屏。",
                "CCP",
                72,
            ),
            (
                "跨域",
                "浏览器的同源策略限制了什么？CORS 预检请求在什么情况下触发？",
                "限制不同源的读取。非简单请求会先发 OPTIONS 预检，"
                "比如自定义头或者 PUT 方法。",
                "CPC",
                66,
            ),
        ],
    },
    {
        "position": "前端开发",
        "domain": "frontend",
        "days_ago": 14,
        "jd": ["熟悉 Vue3 与工程化", "有性能优化经验", "了解前端监控"],
        "must": ["响应式原理", "性能优化"],
        "turns": [
            (
                "响应式原理",
                "Vue3 的响应式原理是什么？和 Vue2 的 Object.defineProperty 相比有什么不同？",
                "Vue3 用 Proxy 拦截 get 和 set，在 get 的时候收集依赖，set 的时候触发更新。"
                "相比 Vue2 的好处是能监听新增属性和数组下标，而且不用递归初始化。"
                "限制是 Proxy 不支持 IE。",
                "CCC",
                91,
            ),
            (
                "副作用",
                "useEffect 的依赖数组怎么写？什么情况下需要清理函数？",
                "依赖数组要写全，effect 里用到的响应式值都要列上。"
                "订阅、定时器、事件监听需要清理函数，不然会叠加。",
                "CCC",
                83,
            ),
            (
                "列表渲染",
                "v-for 的 key 有什么用？为什么推荐使用稳定唯一的 key？",
                "key 是 diff 时识别节点的依据。用索引的话，"
                "列表顺序变化会错误复用组件，导致输入框内容错位。",
                "CCC",
                85,
            ),
            (
                "性能优化",
                "你做过的前端性能优化，前后指标是多少？怎么证明是你的改动带来的？",
                "主要是图片和包体。图片换 webp 加懒加载，包体做了按需引入。"
                "指标有提升，大概快了一半吧。",
                "CPP",
                58,
            ),
            (
                "Core Web Vitals",
                "LCP、CLS、INP 分别衡量什么？你会如何优化 LCP？",
                "LCP 是最大内容绘制，CLS 是布局偏移，INP 是交互响应。"
                "优化 LCP 可以预加载关键资源、减少阻塞渲染的资源、用 CDN。",
                "CCC",
                84,
            ),
            (
                "类型系统",
                "TypeScript 的泛型和类型收窄分别解决什么问题？举一个实际用法。",
                "泛型让函数能适配多种类型还保持类型安全，比如请求封装。"
                "类型收窄是用 typeof 或 in 把联合类型缩小到具体类型。",
                "CCP",
                70,
            ),
        ],
    },
    {
        "position": "Agent 开发",
        "domain": "agent",
        "days_ago": 26,
        "jd": ["有 RAG 或 Agent 落地经验", "熟悉 LangGraph 等编排框架", "了解评估方法"],
        "must": ["状态图", "引用与评估"],
        "turns": [
            (
                "项目架构",
                "讲一个你做的 Agent 项目，工具、状态和失败兜底是怎么设计的？",
                "做的是面试陪练 agent。每轮由模型决定问什么，状态图负责编排，"
                "判卷和决策分开。失败兜底是模型调用失败就降级成题库固定题，"
                "不让整场流程中断。",
                "CCC",
                86,
            ),
            (
                "状态图",
                "LangGraph 的 State、Node、Edge 分别是什么？条件边适合什么场景？",
                "State 是共享状态，Node 是执行单元，Edge 是流转。"
                "条件边适合需要根据结果决定下一步的场景，比如判卷后决定追问还是换题。",
                "CCC",
                88,
            ),
            (
                "切分",
                "RAG 的文档切分怎么做？chunk 太大或太小分别有什么问题？",
                "按语义切，比如标题层级。太大召回不准还浪费上下文，"
                "太小语义不完整。一般加一点重叠。",
                "CPP",
                64,
            ),
            (
                "引用与评估",
                "RAG 回答如何做引用溯源？怎么评估答案是否有依据？",
                "让模型逐句给引用编号，返回后校验编号在来源范围内。"
                "评估可以看无依据句子占比，再人工抽检校准。",
                "CCC",
                85,
            ),
            (
                "幻觉",
                "大模型在 RAG 或工具调用中产生幻觉，你会如何降低？",
                "要求只依据给定资料回答，资料里没有就说不知道。"
                "数字和专有名词做后置校验，看是否出现在原文里。",
                "CCC",
                82,
            ),
            (
                "可观测",
                "Agent 线上效果不稳定，你会记录哪些 trace 来定位问题？",
                "记录输入、每步工具调用和返回、模型决策理由、耗时和 token。"
                "这样能看出是哪一步开始偏的。",
                "CCP",
                74,
            ),
        ],
    },
    {
        "position": "Agent 开发",
        "domain": "agent",
        "days_ago": 17,
        "jd": ["有 RAG 或 Agent 落地经验", "熟悉 LangGraph 等编排框架", "了解评估方法"],
        "must": ["状态图", "引用与评估"],
        "turns": [
            (
                "编排模式",
                "ReAct 和工作流编排分别适合什么场景？为什么不全用 ReAct？",
                "ReAct 适合步骤不固定的探索型任务，工作流适合流程确定的场景。"
                "全用 ReAct 的问题是成本和稳定性，可能绕远路，也不好测试。",
                "CCC",
                87,
            ),
            (
                "状态图",
                "LangGraph 的 State、Node、Edge 分别是什么？条件边适合什么场景？",
                "State 存共享数据，Node 是节点，Edge 连节点。条件边可以做分支。",
                "CPM",
                50,
            ),
            (
                "工具可靠性",
                "工具调用超时、返回格式错误、部分成功，Agent 应该怎么处理？",
                "超时可以重试，格式错误让模型重新生成或者走兜底解析，"
                "部分成功要逐条记录，失败项单独重试。",
                "CPC",
                68,
            ),
            (
                "引用与评估",
                "用 LLM 做 judge 评估答案，如何保证一致性和可信度？",
                "拆维度打分，要求给原文证据，没有证据不给分。"
                "再用人工标注集校准，定期回归。",
                "CCC",
                86,
            ),
            (
                "上下文管理",
                "对话很长导致上下文超限，你会怎么做裁剪或摘要？",
                "保留最近几轮原文，早期做摘要，关键约束单独固化。"
                "工具返回太长就只留关键字段。",
                "CCC",
                83,
            ),
            (
                "采样参数",
                "temperature、top_p、top_k 分别控制什么？在什么场景下调低或调高？",
                "温度控制随机性，top_p 控制累积概率，top_k 控制候选数量。"
                "抽取任务调低，创意任务调高。",
                "CCP",
                76,
            ),
        ],
    },
    {
        "position": "Agent 开发",
        "domain": "agent",
        "days_ago": 6,
        "jd": ["有 RAG 或 Agent 落地经验", "熟悉 LangGraph 等编排框架", "了解评估方法"],
        "must": ["状态图", "引用与评估"],
        "turns": [
            (
                "状态图",
                "LangGraph 的 State、Node、Edge 分别是什么？条件边适合什么场景？",
                "State 是贯穿执行的共享状态，Node 是单个处理步骤，"
                "Edge 定义流转。条件边用在一个节点之后要根据结果走不同分支的场景，"
                "比如判卷后决定追问、换题还是收尾。它把控制流显式化，方便可视化和测试。",
                "CCC",
                93,
            ),
            (
                "中断恢复",
                "LangGraph 的 interrupt 和 checkpoint 如何支持面试官等待用户回答？",
                "在等待节点调用 interrupt 暂停，状态存进 checkpoint。"
                "用户提交后用 Command(resume) 从暂停点继续。"
                "要注意恢复时节点会重跑，所以 interrupt 之前不能有写库副作用。",
                "CCC",
                90,
            ),
            (
                "引用与评估",
                "RAG 回答如何做引用溯源？怎么评估答案是否有依据？",
                "让模型逐句引用并要求引用片段可定位到原文，"
                "返回后校验编号范围；评估看无依据句子比例加人工抽检。",
                "CCP",
                72,
            ),
            (
                "混合检索",
                "BM25 和向量召回结果怎么融合？RRF 和加权分数有什么区别？",
                "RRF 用排名倒数求和，不依赖分数尺度，比较稳。"
                "加权分数要先把两路归一化，能体现置信度但调参麻烦。",
                "CCC",
                88,
            ),
            (
                "记忆",
                "Agent 的短期记忆和长期记忆分别怎么设计？为什么不能都塞进 prompt？",
                "短期放当前任务上下文，长期存摘要和关键事实并建索引。"
                "都塞进 prompt 会超长、贵，还会让模型抓不住重点。",
                "CCC",
                85,
            ),
            (
                "人工介入",
                "哪些节点应该设计人工确认？Human-in-the-loop 如何避免阻塞整个流程？",
                "高风险动作要确认，比如对外发送、删除、资金。"
                "避免阻塞可以用异步确认、超时默认拒绝，只在高风险时触发。",
                "CCP",
                70,
            ),
        ],
    },
    {
        "position": "后端开发",
        "domain": "backend",
        "days_ago": 4,
        "jd": ["熟悉 MySQL 索引与事务", "有 Redis 缓存使用经验", "了解消息队列"],
        "must": ["MySQL索引", "缓存一致性"],
        "turns": [
            (
                "联合索引",
                "有一条 SQL 用了 (a, b, c) 联合索引，但 where 里只用了 b 和 c，还能走索引吗？",
                "不能有效走这个索引，因为不满足最左前缀。"
                "可以考虑新建 (b, c) 索引，或者改写查询补上 a。"
                "具体要看 explain 确认。",
                "CCC",
                84,
            ),
            (
                "MVCC",
                "InnoDB 的 MVCC 是怎么实现的？Read View 在什么时候创建？",
                "用隐藏的事务 ID 和 undo 版本链，配合 Read View 判断可见性。"
                "RC 下每次查询都新建 Read View，RR 下事务内第一次查询创建后复用。",
                "CCC",
                88,
            ),
            (
                "热 key",
                "大促前你预判某个商品会成为热 key，会在架构上做哪些准备？",
                "加本地缓存，热 key 打散成多个副本，读走从节点，入口限流。",
                "CCP",
                68,
            ),
            (
                "消息队列",
                "如何保证本地事务和发消息的原子性？",
                "用本地消息表，业务和消息在同一个事务里落库，再异步投递，"
                "失败重试，消费端幂等。",
                "CCC",
                86,
            ),
            (
                "垃圾回收",
                "如何判断一个对象可以被回收？GC Roots 通常包括哪些对象？",
                "用可达性分析，从 GC Roots 出发标记，不可达就能回收。"
                "GC Roots 包括栈上的引用、静态变量、常量、JNI 引用。",
                "CCC",
                87,
            ),
            (
                "职业规划",
                "你为什么选择后端方向？未来一年最想提升的能力是什么？",
                "我对系统设计比较感兴趣。未来一年想提升的是分布式系统的问题定位能力，"
                "因为现在遇到跨服务的问题还是容易只看自己那一块。",
                "CCP",
                75,
            ),
        ],
    },
    {
        "position": "前端开发",
        "domain": "frontend",
        "days_ago": 2,
        "jd": ["熟悉 Vue3 与工程化", "有性能优化经验", "了解前端监控"],
        "must": ["响应式原理", "性能优化"],
        "turns": [
            (
                "渲染性能",
                "重排和重绘有什么区别？哪些操作会触发重排？",
                "重排是布局变化，重绘是样式变化但不影响布局。"
                "改宽高、位置、字体大小会重排，改颜色只重绘。",
                "CCC",
                85,
            ),
            (
                "响应式原理",
                "Vue3 的响应式原理是什么？和 Vue2 的 Object.defineProperty 相比有什么不同？",
                "Proxy 代理整个对象，get 收集依赖，set 触发更新。"
                "比 Vue2 强在能监听新增属性和数组索引，也不用递归初始化。"
                "要注意解构会丢响应式。",
                "CCC",
                90,
            ),
            (
                "懒加载",
                "首屏加载慢，你会怎么做代码分割和懒加载？",
                "路由级动态 import，组件级异步加载，图片用 loading=lazy，"
                "关键资源 preload，非关键的 prefetch。",
                "CCC",
                84,
            ),
            (
                "XSS/CSRF",
                "XSS 和 CSRF 的区别是什么？前端分别能做哪些防护？",
                "XSS 是注入脚本，CSRF 是借用你的登录态发请求。"
                "XSS 靠转义和 CSP，CSRF 靠 SameSite 和 token。",
                "CCC",
                86,
            ),
            (
                "性能优化",
                "你做过的前端性能优化，前后指标是多少？怎么证明是你的改动带来的？",
                "LCP 从 4.1 秒到 1.9 秒。用 RUM 的 P75，"
                "主要改的是图片格式和首屏资源优先级，改完对比了两周的曲线。",
                "CCC",
                91,
            ),
            (
                "项目架构",
                "项目越来越大，多人协作经常冲突，你会怎么划分目录和边界？",
                "按业务域分目录，明确依赖方向，公共层不放业务逻辑，"
                "用 lint 规则约束跨层引用。",
                "CCP",
                73,
            ),
        ],
    },
]

# 每场追加一条"明显答砸"的轮次：让薄弱点沉淀有足够样本，
# 也是成长闭环里 Fix/Review 的真实来源。
FAILED_BANK: dict[str, list[tuple[str, str, str, int]]] = {
    "backend": [
        (
            "垃圾回收",
            "G1 的 Region 是怎么划分的？为什么它能做到可预测的停顿？",
            "G1 就是把堆分成很多块，叫 Region。然后根据回收价值排序，优先回收收益高的。"
            "停顿好像是可以设置目标时间的。",
            48,
        ),
        (
            "TCP",
            "TCP 三次握手和四次挥手的过程是什么？为什么挥手需要四次？",
            "三次握手就是 SYN、SYN-ACK、ACK。挥手是四次，因为要等两边都发完数据。",
            45,
        ),
        (
            "锁",
            "synchronized 和 ReentrantLock 有什么区别？各自适合什么场景？",
            "ReentrantLock 更灵活，可以设置公平锁，还能中断。synchronized 是关键字。",
            52,
        ),
        (
            "限流",
            "固定窗口限流的临界问题是什么？怎么解决？",
            "就是在窗口边界的时候流量会突增。可以改成滑动窗口。",
            55,
        ),
        (
            "类加载",
            "类加载的双亲委派模型解决了什么问题？有哪些打破双亲委派的场景？",
            "双亲委派就是先让父加载器加载。打破的话，像有些框架会自己加载类。",
            50,
        ),
    ],
    "frontend": [
        (
            "构建工具",
            "Vite 和 Webpack 的构建原理有什么不同？为什么 Vite 开发启动更快？",
            "Vite 更快是因为它用了 esbuild，Webpack 是用 JS 写的所以慢。",
            46,
        ),
        (
            "存储",
            "Cookie、localStorage、sessionStorage 有什么区别？各自适合存什么？",
            "localStorage 是本地存储，sessionStorage 是会话存储，Cookie 会跟着请求发。",
            54,
        ),
        (
            "类型系统",
            "TypeScript 的泛型和类型收窄分别解决什么问题？举一个实际用法。",
            "泛型就是可以传类型参数，类型收窄就是把类型范围缩小。",
            49,
        ),
        (
            "渲染性能",
            "重排和重绘有什么区别？哪些操作会触发重排？",
            "重排是重新排版，重绘是重新画。改样式会触发。",
            56,
        ),
    ],
    "agent": [
        (
            "向量召回",
            "Embedding 检索的基本流程是什么？为什么还需要 BM25？",
            "先把文档转成向量存起来，查询的时候也转成向量，然后算相似度。"
            "BM25 是另一种检索方式。",
            47,
        ),
        (
            "工具可靠性",
            "工具调用超时、返回格式错误、部分成功，Agent 应该怎么处理？",
            "超时就重试，格式错误重新调一次，部分成功就当成成功处理。",
            50,
        ),
        (
            "记忆",
            "Agent 的短期记忆和长期记忆分别怎么设计？为什么不能都塞进 prompt？",
            "短期记忆就是当前对话，长期记忆存在数据库里。都塞进去会太长。",
            53,
        ),
    ],
}


def _append_failed_turn(
    db, session: InterviewSession, spec: tuple[str, str, str, int], index: int
) -> InterviewTurn:
    """追加一条低分轮次，作为薄弱点的真实来源。"""
    competency, question, answer, score = spec
    judgement = _build_judgement(db, competency, answer, "CPM", score)
    turn = InterviewTurn(
        session_id=session.id,
        turn_index=index,
        action="ask",
        source="bank",
        depth=0,
        competency=competency,
        question=question,
        rationale="",
        expected_points=[row["point"] for row in judgement["point_results"]],
        rubric={"must": [], "bonus": []},
        answer=answer,
        judgement=judgement,
        verdict=judgement["verdict"],
        score=score,
        answered_at=session.started_at + timedelta(minutes=3 * index),
        created_at=session.started_at + timedelta(minutes=3 * index - 2),
    )
    db.add(turn)
    db.flush()
    return turn


def _points_for(db, competency: str, count: int) -> list[str]:
    """用题库里该能力项的真实评分要点。

    以前的写法是拼三句模板（「XX 的核心机制说清楚」「结合具体场景或数据说明」），
    导致复盘时看到的缺口全是空话——这是数据质量问题，不是判卷问题。
    题库里找不到该能力项时才退回模板。
    """
    from sqlalchemy import select

    from app.models import InterviewQuestion

    rows = list(
        db.scalars(
            select(InterviewQuestion)
            .where(
                InterviewQuestion.competency == competency,
                InterviewQuestion.status == "published",
            )
            .limit(2)
        ).all()
    )
    points: list[str] = []
    for row in rows:
        for item in row.expected_points or []:
            text = str(item).strip()
            if text and text not in points:
                points.append(text)
    if len(points) >= count:
        return points[:count]

    for item in (
        f"{competency}的核心机制",
        f"{competency}的适用边界",
        "结合具体场景或数据说明",
    ):
        if len(points) >= count:
            break
        if item not in points:
            points.append(item)
    return points[:count]


def _quote_from(answer: str, index: int) -> str:
    """从回答里取一段原文作为引用，保证可定位。"""
    text = answer.strip()
    if not text:
        return ""
    span = max(8, min(22, len(text) // 3))
    start = min(index * 12, max(0, len(text) - span))
    return text[start : start + span]


def _build_judgement(
    db, competency: str, answer: str, marks: str, score: int
) -> dict[str, Any]:
    points = _points_for(db, competency, len(marks))
    rows: list[dict[str, Any]] = []
    hit: list[str] = []
    partial: list[str] = []
    missing: list[str] = []
    for i, mark in enumerate(marks):
        status = {"C": "covered", "P": "partial", "M": "missing"}[mark]
        point = points[i]
        row = {
            "id": i + 1,
            "point": point,
            "status": status,
            "quote": _quote_from(answer, i) if status != "missing" else "",
            "verified": status != "missing",
            "note": "",
        }
        rows.append(row)
        if status == "covered":
            hit.append(point)
        elif status == "partial":
            partial.append(point)
        else:
            missing.append(point)

    verdict = "good" if score >= 78 else "partial" if score >= 55 else "bad"
    depth = "applied" if score >= 85 else "understood" if score >= 65 else "recall"
    dimensions = {
        "coverage": round(25 * (len(hit) + 0.5 * len(partial)) / max(1, len(points))),
        "specificity": max(4, min(25, round(score * 0.25))),
        "reasoning": max(4, min(25, round(score * 0.22))),
        "authenticity": max(3, min(15, round(score * 0.14))),
        "clarity": max(2, min(10, round(score * 0.1))),
    }
    feedback = (
        "要点基本讲到了，细节可以再具体一点。"
        if verdict == "good"
        else "说到了方向，但关键机制或边界还没讲透。"
        if verdict == "partial"
        else "这一轮基本没答到要点。"
    )
    return {
        "verdict": verdict,
        "score": score,
        "hit_points": hit,
        "partial_points": partial,
        "missing_points": missing,
        "followup_hint": "",
        "feedback": feedback,
        "dimensions": dimensions,
        "evidence": [
            {"point": row["point"], "quote": row["quote"]} for row in rows if row["quote"]
        ],
        "depth": depth,
        "probe_needed": False,
        "probe_target": "",
        "hedging": [],
        "contradiction": "none",
        "declared_unknown": score < 40,
        "capped_by": "",
        "point_results": rows,
    }


DEMO_RESUMES: list[dict[str, Any]] = [
    {
        "filename": "后端开发-3年-演示.pdf",
        "days_ago": 21,
        "raw_text": (
            "张明 | 后端开发工程师 | 3 年经验\n"
            "教育经历\n"
            "2016.09-2020.06 华东理工大学 软件工程 本科\n"
            "工作经历\n"
            "2021.03-2024.06 某电商公司 后端开发工程师\n"
            "项目经历\n"
            "订单履约系统（2023.05-2024.03）\n"
            "负责订单状态机与履约调度模块，使用 Spring Cloud 拆分服务，"
            "上线后订单状态错乱问题下降 90%。\n"
            "引入 Redis 缓存热点商品，接口 P95 从 320ms 降到 90ms。\n"
            "使用 RocketMQ 解耦库存扣减与积分发放，消费失败进入死信队列。\n"
            "技能\n"
            "Java、Spring Boot、MySQL、Redis、RocketMQ、Docker\n"
        ),
        "score": 68,
        "dimensions": [
            {"name": "项目深度", "score": 66},
            {"name": "技术广度", "score": 74},
            {"name": "表达结构", "score": 64},
            {"name": "成果量化", "score": 58},
            {"name": "岗位匹配", "score": 78},
        ],
        "issues": [
            {
                "type": "quantify",
                "severity": "high",
                "dimension": "成果量化",
                "quote": "负责订单状态机与履约调度模块",
                "quote_verified": True,
                "problem": "只写了职责，没有写这个模块的规模与结果，面试官无法判断难度。",
                "rewritten": "负责订单状态机与履约调度模块（日均 12 万单），"
                "把状态流转收敛到状态机后，状态错乱工单从每月 30 起降到 3 起。",
            },
            {
                "type": "depth",
                "severity": "medium",
                "dimension": "项目深度",
                "quote": "使用 RocketMQ 解耦库存扣减与积分发放",
                "quote_verified": True,
                "problem": "只说了用了 MQ，没有说清消息不丢、不重复消费是怎么保证的。",
                "rewritten": "使用 RocketMQ 解耦库存扣减与积分发放，"
                "生产端本地消息表保证不丢，消费端以订单号+操作类型做幂等，"
                "失败重试三次后进死信队列人工处理。",
            },
            {
                "type": "structure",
                "severity": "low",
                "dimension": "表达结构",
                "quote": "引入 Redis 缓存热点商品，接口 P95 从 320ms 降到 90ms。",
                "quote_verified": True,
                "problem": "结果很好，但缺少\"怎么定位到热点\"这一步，显得像直接套方案。",
                "rewritten": "通过慢查询与热 key 采样定位到商品详情页的读放大，"
                "引入 Redis 缓存热点商品后，接口 P95 从 320ms 降到 90ms。",
            },
        ],
        "summary": (
            "整体是一份有真实产出的后端简历，量化意识已经出现，但多处只写\"做了什么\"，"
            "没写\"为什么这么做、结果如何验证\"。优先补项目深度与成果量化两块。"
        ),
        "claims": [
            (
                "project",
                "订单履约系统",
                "负责订单状态机与履约调度模块，使用 Spring Cloud 拆分服务",
                ["Spring Cloud"],
                "后端负责人",
            ),
            (
                "skill",
                "Redis 缓存优化",
                "引入 Redis 缓存热点商品，接口 P95 从 320ms 降到 90ms",
                ["Redis"],
                "主要开发",
            ),
            (
                "skill",
                "RocketMQ 消息解耦",
                "使用 RocketMQ 解耦库存扣减与积分发放，消费失败进入死信队列",
                ["RocketMQ"],
                "主要开发",
            ),
        ],
    },
    {
        "filename": "前端开发-3年-演示.pdf",
        "days_ago": 12,
        "raw_text": (
            "李婷 | 前端开发工程师 | 3 年经验\n"
            "教育经历\n"
            "2017.09-2021.06 南京邮电大学 数字媒体技术 本科\n"
            "工作经历\n"
            "2021.07-2024.08 某 SaaS 公司 前端开发工程师\n"
            "项目经历\n"
            "运营数据看板（2023.02-2024.05）\n"
            "使用 Vue3 + Vite 重构原有后台，首屏加载从 3.4s 降到 1.5s。\n"
            "封装统一请求层与错误处理，接口异常定位时间从小时级降到分钟级。\n"
            "接入前端监控，白屏与资源加载失败可自动告警。\n"
            "技能\n"
            "Vue3、TypeScript、Vite、Pinia、ECharts\n"
        ),
        "score": 74,
        "dimensions": [
            {"name": "项目深度", "score": 72},
            {"name": "技术广度", "score": 76},
            {"name": "表达结构", "score": 78},
            {"name": "成果量化", "score": 70},
            {"name": "岗位匹配", "score": 74},
        ],
        "issues": [
            {
                "type": "depth",
                "severity": "medium",
                "dimension": "项目深度",
                "quote": "使用 Vue3 + Vite 重构原有后台，首屏加载从 3.4s 降到 1.5s。",
                "quote_verified": True,
                "problem": "没写优化手段与测量口径，容易被追问到答不上来。",
                "rewritten": "使用 Vue3 + Vite 重构原有后台，按路由拆包并对"
                "高频路由做预加载，首屏 LCP 的 P75 从 3.4s 降到 1.5s（RUM 采样两周）。",
            },
            {
                "type": "quantify",
                "severity": "medium",
                "dimension": "成果量化",
                "quote": "接入前端监控，白屏与资源加载失败可自动告警。",
                "quote_verified": True,
                "problem": "只说接了监控，没说覆盖率和实际发现问题的效果。",
                "rewritten": "接入前端监控（错误采样 + 关键接口成功率），"
                "上线后两次发版白屏在 10 分钟内被定位并回滚。",
            },
        ],
        "summary": (
            "前端方向匹配度不错，重构与监控都有实际结果。"
            "主要问题是关键结果缺少测量口径，建议每条结果补上\"怎么测、测了多久\"。"
        ),
        "claims": [
            (
                "project",
                "运营数据看板重构",
                "使用 Vue3 + Vite 重构原有后台，首屏加载从 3.4s 降到 1.5s",
                ["Vue3", "Vite"],
                "前端负责人",
            ),
            (
                "skill",
                "前端监控",
                "接入前端监控，白屏与资源加载失败可自动告警",
                ["监控"],
                "主要开发",
            ),
            (
                "skill",
                "请求层封装",
                "封装统一请求层与错误处理，接口异常定位时间从小时级降到分钟级",
                ["TypeScript"],
                "主要开发",
            ),
        ],
    },
]


def _seed_resume(db, user: User, spec: dict[str, Any]) -> int:
    """写入一份简历 + 诊断报告 + 要点，让简历页不是空的。"""
    created = datetime.now() - timedelta(days=spec["days_ago"])
    resume = Resume(
        user_id=user.id,
        filename=spec["filename"],
        file_path=f"demo/{spec['filename']}",
        file_size=len(spec["raw_text"].encode("utf-8")),
        raw_text=spec["raw_text"],
        sections={
            "other": [line for line in spec["raw_text"].splitlines() if line.strip()][:2],
            "education": [],
            "experience": [],
            "projects": [],
            "skills": [],
        },
        parse_status="done",
        created_at=created,
        updated_at=created,
    )
    db.add(resume)
    db.flush()

    for claim_type, title, quote, tags, role in spec["claims"]:
        db.add(
            ResumeClaim(
                resume_id=resume.id,
                claim_type=claim_type,
                title=title,
                evidence_quote=quote,
                tech_tags=tags,
                metrics={},
                role=role,
                confidence=0.9,
                created_at=created,
            )
        )

    db.add(
        DiagnosisReport(
            resume_id=resume.id,
            has_jd=True,
            overall_score=spec["score"],
            dimension_scores=spec["dimensions"],
            issues=spec["issues"],
            summary=spec["summary"],
            trace={"source": "seed_demo_interviews"},
            model="demo-fixture",
            prompt_version="v1",
            created_at=created,
        )
    )
    db.flush()
    return resume.id


def _ensure_user(db, username: str) -> User:
    user = db.scalar(select(User).where(User.username == username))
    if user is not None:
        return user
    user = User(
        username=username,
        password_hash=hash_password(DEMO_PASSWORD),
    )
    db.add(user)
    db.commit()
    db.refresh(user)
    print(f"[seed] 创建用户 {username}（密码 {DEMO_PASSWORD}）")
    return user


def _clear_user_data(db, user_id: int) -> None:
    session_ids = list(
        db.scalars(select(InterviewSession.id).where(InterviewSession.user_id == user_id)).all()
    )
    point_ids = list(
        db.scalars(select(WeakPoint.id).where(WeakPoint.user_id == user_id)).all()
    )
    resume_ids = list(
        db.scalars(select(Resume.id).where(Resume.user_id == user_id)).all()
    )
    if point_ids:
        db.execute(
            delete(WeakPointPractice).where(WeakPointPractice.weak_point_id.in_(point_ids))
        )
    db.execute(delete(WeakPoint).where(WeakPoint.user_id == user_id))
    if session_ids:
        db.execute(delete(InterviewTurn).where(InterviewTurn.session_id.in_(session_ids)))
        db.execute(delete(InterviewSession).where(InterviewSession.id.in_(session_ids)))
    if resume_ids:
        db.execute(delete(ResumeClaim).where(ResumeClaim.resume_id.in_(resume_ids)))
        db.execute(
            delete(DiagnosisReport).where(DiagnosisReport.resume_id.in_(resume_ids))
        )
        db.execute(delete(Resume).where(Resume.id.in_(resume_ids)))
    db.commit()
    print(
        f"[seed] 清理旧数据：{len(session_ids)} 场面试、{len(point_ids)} 条薄弱点、"
        f"{len(resume_ids)} 份简历"
    )


def _make_session(db, user: User, scenario: dict[str, Any], index: int) -> InterviewSession:
    started = datetime.now() - timedelta(days=scenario["days_ago"])
    session = InterviewSession(
        user_id=user.id,
        position=scenario["position"],
        jd_text="；".join(scenario["jd"]),
        status="finished",
        max_questions=10,
        min_questions=5,
        asked_count=len(scenario["turns"]) + 1,
        started_at=started,
        finished_at=started + timedelta(minutes=38 + index),
        briefing={
            "version": 1,
            "domain": scenario["domain"],
            "position": scenario["position"],
            "jd_requirements": [
                {"text": item, "kind": "must" if i < 2 else "nice", "competency": scenario["must"][i] if i < len(scenario["must"]) else ""}
                for i, item in enumerate(scenario["jd"])
            ],
            "catalog": [],
            "claims": [],
            "resume_excerpt": "",
        },
    )
    db.add(session)
    db.flush()
    return session


def _make_turns(
    db, session: InterviewSession, scenario: dict[str, Any], rng: random.Random
) -> list[InterviewTurn]:
    turns: list[InterviewTurn] = []
    base_time = session.started_at
    for i, (competency, question, answer, marks, score) in enumerate(scenario["turns"], start=1):
        judgement = _build_judgement(db, competency, answer, marks, score)
        turn = InterviewTurn(
            session_id=session.id,
            turn_index=i,
            action="ask",
            source="bank",
            depth=0,
            competency=competency,
            question=question,
            rationale="",
            expected_points=[row["point"] for row in judgement["point_results"]],
            rubric={"must": [], "bonus": []},
            answer=answer,
            judgement=judgement,
            verdict=judgement["verdict"],
            score=score,
            answered_at=base_time + timedelta(minutes=3 * i),
            created_at=base_time + timedelta(minutes=3 * i - 2),
        )
        db.add(turn)
        turns.append(turn)
    db.flush()
    return turns


def _finish_session(
    db, session: InterviewSession, turns: list[InterviewTurn]
) -> dict[str, int]:
    score, decision, notes, per_competency = aggregate_score(
        turns=turns, briefing=session.briefing
    )
    session.overall_score = score
    session.summary = (
        f"整体 {score} 分（{decision}）。"
        + ("能力覆盖比较均衡。" if score >= 78 else "部分能力项还需要补。")
    )
    session.evaluation = {
        "score": score,
        "decision": decision,
        "headline": "整体表现" + ("扎实" if score >= 82 else "中等" if score >= 70 else "偏弱"),
        "description": session.summary,
        "stats": [
            {"label": "作答轮次", "value": str(len(turns)), "suffix": "轮"},
            {"label": "加权总分", "value": str(score), "suffix": "分"},
        ],
        "strengths": [
            f"{name}：{round(value)} 分"
            for name, value in sorted(per_competency.items(), key=lambda kv: -kv[1])[:2]
        ],
        "improvements": [
            f"{name}：{round(value)} 分"
            for name, value in sorted(per_competency.items(), key=lambda kv: kv[1])[:2]
        ],
        "dimensions": [],
    }
    return growth.sync_from_interview(db, session, turns)


def _advance_points(db, user: User, rng: random.Random) -> dict[str, int]:
    """把一部分薄弱点推进到 fixed / resolved，并补练习记录。"""
    points = list(
        db.scalars(
            select(WeakPoint)
            .where(WeakPoint.user_id == user.id)
            .order_by(WeakPoint.id.asc())
        ).all()
    )
    now = datetime.now()
    fixed = resolved = 0
    for i, point in enumerate(points):
        gap = (point.gap_point or "").strip() or f"{point.topic}的关键机制"
        point.gap_point = gap

        if i % 4 == 0:
            # 已掌握：走完几轮复查
            point.status = "resolved"
            point.resolved = True
            point.mastery_score = 100
            point.review_stage = 4
            point.interval_days = 30
            point.ease_factor = 2.6
            point.fix_count = 2
            point.review_count = 4
            point.last_reviewed_at = now - timedelta(days=rng.randint(3, 20))
            point.next_review_at = None
            resolved += 1
            start = point.mastery_score
            _add_practice(
                db, user, point, "fix", True, now - timedelta(days=22), 1,
                mastery_before=start,
            )
            _add_practice(
                db, user, point, "review", True, now - timedelta(days=18), 2,
                mastery_before=min(100, start + 24),
            )
            _add_practice(
                db, user, point, "review", True, now - timedelta(days=9), 4,
                mastery_before=min(100, start + 48),
            )
        elif i % 4 == 1:
            # 待复查且已到期（进今日队列）
            point.status = "fixed"
            point.resolved = False
            point.review_stage = 2
            point.interval_days = 3
            point.ease_factor = 2.5
            point.fix_count = 1
            point.review_count = 1
            point.next_review_at = now - timedelta(hours=rng.randint(2, 30))
            point.last_reviewed_at = now - timedelta(days=4)
            fixed += 1
            start = point.mastery_score
            _add_practice(
                db, user, point, "fix", True, now - timedelta(days=7), 1,
                mastery_before=start,
            )
            _add_practice(
                db, user, point, "review", True, now - timedelta(days=4), 2,
                mastery_before=min(100, start + 22),
            )
        elif i % 4 == 2:
            # 已修复，等待未来复查
            point.status = "fixed"
            point.resolved = False
            point.review_stage = 1
            point.interval_days = 1
            point.ease_factor = 2.5
            point.fix_count = 1
            point.review_count = 0
            point.next_review_at = now + timedelta(days=rng.randint(1, 4))
            fixed += 1
            _add_practice(db, user, point, "fix", True, now - timedelta(days=1), 1)
        else:
            # 待修复
            point.status = "open"
            point.resolved = False
            point.review_stage = 0
            point.interval_days = 0
            point.fix_count = 0
            point.review_count = 0
            point.next_review_at = None
    db.commit()
    return {"fixed": fixed, "resolved": resolved}


def _add_practice(
    db,
    user: User,
    point: WeakPoint,
    kind: str,
    covered: bool,
    when: datetime,
    stage_after: int,
    mastery_before: int | None = None,
) -> None:
    gap = point.gap_point or point.topic
    judgement = _build_judgement(
        db,
        point.topic,
        f"覆盖索引把查询列放进索引里，避免回表；{gap}这一点要讲清取舍。",
        "CCC" if covered else "CMP",
        86 if covered else 52,
    )
    db.add(
        WeakPointPractice(
            user_id=user.id,
            weak_point_id=point.id,
            kind=kind,
            question_id=None,
            question=f"用 1-3 句话补上：{gap}",
            answer=f"覆盖索引把查询列放进索引里，避免回表；{gap}这一点要讲清取舍。",
            verdict=judgement["verdict"],
            score=judgement["score"],
            mastery_before=(
                point.mastery_score if mastery_before is None else mastery_before
            ),
            mastery_after=min(
                100,
                (point.mastery_score if mastery_before is None else mastery_before)
                + (24 if covered else 6),
            ),
            created_at=when,
            judgement=judgement,
            gap_covered=covered,
            stage_before=max(0, stage_after - 1),
            stage_after=stage_after,
        )
    )


def main() -> int:
    parser = argparse.ArgumentParser(description="生成有参考价值的历史面试数据")
    parser.add_argument("--user", default=DEMO_USERNAME, help="写入哪个账号（不存在则创建）")
    parser.add_argument("--limit", type=int, default=len(SCENARIOS), help="生成前 N 场")
    parser.add_argument("--reset", action="store_true", help="先清理该账号已有面试与薄弱点")
    parser.add_argument("--dry-run", action="store_true", help="只打印计划，不写库")
    args = parser.parse_args()

    scenarios = SCENARIOS[: max(1, args.limit)]
    # 每场额外追加一条答砸轮，所以总轮数是 turns 之和 + 场数
    total_turns = sum(len(item["turns"]) + 1 for item in scenarios)
    print(
        f"[seed] 计划：{len(scenarios)} 场面试、{total_turns} 轮问答，写入账号 {args.user}"
    )
    if args.dry_run:
        for item in scenarios:
            print(f"  - {item['position']} / {item['domain']} / {len(item['turns'])} 轮")
        print("[seed] dry-run，不写数据库")
        return 0

    db = SessionLocal()
    try:
        user = _ensure_user(db, args.user)
        if args.reset:
            _clear_user_data(db, user.id)

        existing = db.scalar(
            select(InterviewSession.id).where(InterviewSession.user_id == user.id).limit(1)
        )
        if existing is not None and not args.reset:
            print(
                "[seed] 该账号已有面试数据，为避免重复请加 --reset 后再执行",
                file=sys.stderr,
            )
            return 1

        rng = random.Random(20261124)

        resume_ids = [_seed_resume(db, user, spec) for spec in DEMO_RESUMES]
        db.commit()
        print(f"[seed] 简历：{len(resume_ids)} 份（含诊断报告与要点）")

        created_points = {"created": 0, "reopened": 0}
        for index, scenario in enumerate(scenarios):
            session = _make_session(db, user, scenario, index)
            turns = _make_turns(db, session, scenario, rng)
            bank = FAILED_BANK[scenario["domain"]]
            turns.append(
                _append_failed_turn(
                    db, session, bank[index % len(bank)], len(turns) + 1
                )
            )
            session.asked_count = len(turns) + 1
            result = _finish_session(db, session, turns)
            created_points["created"] += result["created"]
            created_points["reopened"] += result["reopened"]
            db.commit()
            print(
                f"  · {scenario['position']}（{scenario['days_ago']} 天前）"
                f"{len(turns)} 轮，总分 {session.overall_score}"
            )

        advanced = _advance_points(db, user, rng)
        count = len(
            list(db.scalars(select(WeakPoint.id).where(WeakPoint.user_id == user.id)).all())
        )
        practice = len(
            list(
                db.scalars(
                    select(WeakPointPractice.id).where(WeakPointPractice.user_id == user.id)
                ).all()
            )
        )
        print(
            f"[seed] 完成：薄弱点新增 {created_points['created']}、复发 "
            f"{created_points['reopened']}，共 {count} 条；练习记录 {practice} 条"
        )
        print(
            f"[seed] 状态分布：待复查 {advanced['fixed']}、已掌握 {advanced['resolved']}、"
            f"待修复 {count - advanced['fixed'] - advanced['resolved']}"
        )
        print(f"[seed] 登录账号：{args.user} / {DEMO_PASSWORD}")
        return 0
    finally:
        db.close()


if __name__ == "__main__":
    raise SystemExit(main())
