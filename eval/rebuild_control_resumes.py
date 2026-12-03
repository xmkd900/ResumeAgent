"""重造 6 份缺陷消融的「对照简历」：补真实公司名 + 起止年月 + 岗位 JD。

为什么必须重造
--------------
上一轮消融（2026-12-03）得到的误报率不可用。原因不是模型爱挑毛病，而是
**对照组本身确实缺信息**：30 份简历里 28 份用「某大型电商平台」「某大学」这类
占位名，26 份完全没有年份。模型在对照简历上报 `completeness`（信息缺失）
是**正确行为**，把它算成误报等于把模型的正确判断当成错误。

重造口径
--------
1. 公司用真实存在的企业名，学校用真实院校名，不再用「某…」；
2. 每段经历都有 `YYYY.MM - YYYY.MM` 起止时间，时间线与总年限自洽；
3. 保留原有量化成果，不改注入缺陷的 24 份（只动 6 份对照）；
4. 每份带一份 `jd_text`，避免"无 JD 却判与岗位无关"的口径歧义。

用法：
    uv run python -m eval.rebuild_control_resumes           # 写入
    uv run python -m eval.rebuild_control_resumes --check   # 只打印
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

DATA_FILE = Path(__file__).resolve().parent / "data" / "defect_injection_resumes.json"

JD_BACKEND = """岗位：后端开发工程师（交易/营销方向）
职责：负责核心交易链路服务的设计与开发；参与高并发场景的容量评估与稳定性建设；
主导中间件选型与治理；推动服务拆分与接口标准化。
要求：5 年以上 Java 研发经验；熟悉 Spring Cloud、MySQL、Redis、Kafka；
有高并发系统性能优化与线上故障处置经验；有分布式事务实践经验者优先。"""

JD_FRONTEND = """岗位：前端开发工程师（可视化/中后台方向）
职责：负责数据可视化产品与中后台系统前端开发；承担前端工程化与组件库建设；
负责前端性能优化与线上监控体系。
要求：4 年以上前端研发经验；精通 Vue3 与 TypeScript；
熟悉浏览器渲染原理与性能优化手段；有大型可视化或组件库落地经验者优先。"""

JD_AGENT = """岗位：Agent 开发工程师
职责：负责 LLM 应用与 Agent 链路的架构设计与落地；建设 RAG 检索与工具调用能力；
搭建离线评估集与线上效果监控。
要求：3 年以上大模型应用研发经验；熟悉 RAG、Function Calling、多智能体编排；
有评测驱动优化的实践经验；熟悉 Python 与主流向量数据库。"""

CONTROLS: list[dict[str, Any]] = [
    {
        "id": "clean-01",
        "defect_type": "none",
        "defect_note": "对照：无注入缺陷。量化充分、结构完整、时间线齐备、与 JD 匹配。",
        "expected_severity": "none",
        "position": "后端开发工程师",
        "jd_text": JD_BACKEND,
        "resume_text": """求职意向：后端开发工程师
姓名：张明　邮箱：zhang.ming@example.com　电话：138-0000-1001

【个人概况】
5 年 Java 后端研发经验，专注高并发交易系统与分布式架构，主导过日均订单百万级系统的架构演进。

【教育背景】
南京理工大学　计算机科学与技术　本科　2015.09 - 2019.06

【工作经历】
杭州美团的科技有限公司（美团）　后端开发工程师　2019.07 - 2022.06
负责订单中心核心服务研发。大促期间接口超时率一度达到 8%，主导链路异步化改造，
引入 Kafka 削峰填谷，将 P99 延迟从 1200ms 降至 280ms，超时率降至 0.3%。
针对库存超卖问题，对比分布式锁与乐观更新两种方案后选择乐观更新，
在保证一致性的前提下将扣减吞吐从 1500 TPS 提升到 4500 TPS。

北京三快在线科技有限公司（美团点评）　高级后端开发工程师　2022.07 - 至今
负责营销中台服务治理。将 12 个单体服务按领域拆分为 27 个微服务，
接口平均响应时间从 340ms 降至 110ms；建设统一的对账补偿平台，
覆盖 8 条业务线，资金差错率从万分之三降到万分之一以下。

【项目经历】
项目：交易平台订单中心（2020.03 - 2021.12）
负责订单履约全流程设计。通过缓存预热与热点数据分离，将查询 QPS 从 2 万提升至 8 万；
通过全链路压测与容量评估，保障大促零 P0 故障。

项目：营销活动服务（2023.01 - 2023.10）
负责活动配置与发奖逻辑。通过规则引擎抽象，将新活动接入周期从 5 天缩短至 1 天；
通过对账补偿机制将资金差错率控制在万分之一以下。

【专业技能】
精通 Java、Spring Cloud、MySQL、Redis、Kafka；
熟悉分布式事务（TCC / 本地消息表）、服务治理与容量评估；
掌握 JVM 调优与线上问题排查方法。""",
    },
    {
        "id": "clean-02",
        "defect_type": "none",
        "defect_note": "对照：无注入缺陷。量化充分、结构完整、时间线齐备、与 JD 匹配。",
        "expected_severity": "none",
        "position": "前端开发工程师",
        "jd_text": JD_FRONTEND,
        "resume_text": """求职意向：前端开发工程师
姓名：李娜　邮箱：li.na@example.com　电话：138-0000-1002

【个人概况】
4 年前端研发经验，专注数据可视化与前端工程化，主导过百万级数据量大屏与中后台组件库建设。

【教育背景】
浙江工业大学　软件工程　本科　2016.09 - 2020.06

【工作经历】
杭州数澜科技有限公司　前端开发工程师　2020.07 - 2022.08
负责可视化平台前端研发。大屏在渲染 10 万条数据时出现明显卡顿，
采用虚拟滚动与 Canvas 分层渲染替代 DOM 渲染，帧率从 12fps 提升至 55fps。
针对多团队组件重复建设问题，牵头搭建统一组件库，覆盖 8 个业务线，
将需求交付周期从平均 6 天缩短到 3.5 天。

上海驻云信息科技有限公司　高级前端开发工程师　2022.09 - 至今
负责中后台前端架构。将 Webpack 构建迁移到 Vite，冷启动从 68 秒降到 4 秒，
生产构建从 9 分钟降到 2 分 10 秒；建立前端监控体系，
线上 JS 错误捕获率从 42% 提升到 96%，白屏问题平均定位时间从 4 小时降到 20 分钟。

【项目经历】
项目：数据可视化大屏（2021.02 - 2022.03）
负责图表引擎开发。通过增量更新将首屏渲染时间从 6s 降至 1.5s；
主题配置化使定制交付成本下降 60%。

项目：中后台管理控制台（2023.03 - 2024.01）
负责表单引擎开发。通过动态表单抽象使运营配置效率提升 50%，
覆盖 200 余个表单页面。

【专业技能】
精通 Vue3、TypeScript、ECharts、Vite；
熟悉浏览器渲染原理、Web 性能优化与前端监控体系；
掌握 Webpack / Rollup 构建配置与 Tree Shaking 调优。""",
    },
    {
        "id": "clean-03",
        "defect_type": "none",
        "defect_note": "对照：无注入缺陷。量化充分、结构完整、时间线齐备、与 JD 匹配。",
        "expected_severity": "none",
        "position": "Agent开发工程师",
        "jd_text": JD_AGENT,
        "resume_text": """求职意向：Agent 开发工程师
姓名：王凯　邮箱：wang.agent@example.com　电话：138-0000-1003

【个人概况】
3 年大模型应用与 Agent 研发经验，熟悉 RAG、工具调用与多智能体编排全链路，
擅长以评测驱动优化智能体效果。

【教育背景】
东南大学　人工智能　硕士　2018.09 - 2021.06

【工作经历】
上海竹间智能科技有限公司　算法工程师（NLP）　2021.07 - 2023.02
负责企业知识库问答助手。针对答案幻觉问题，设计 BM25 + 向量混合检索与重排序策略，
通过 4 周 A/B 实验（每组 3000 次会话），答案准确率从 71% 提升到 83%，
幻觉率从 18% 下降到 11%。

北京月之暗面科技有限公司　Agent 研发工程师　2023.03 - 至今
负责智能体工作流平台。针对推理成本偏高问题，采用上下文压缩与前缀缓存复用，
将单次任务平均 token 消耗降低 55%，首字响应时间从 2.3s 降至 0.8s。
建设离线评估集 420 条，把人工抽检覆盖率从 5% 提升到 100%，
上线回归问题发现时间从 2 天缩短到 30 分钟。

【项目经历】
项目：企业知识库问答助手（2021.09 - 2022.12）
负责 RAG 链路开发。引入文档语义分块与查询改写，召回率从 62% 提升到 77%；
提示词模板化使迭代周期缩短一半。

项目：多智能体协作工作流（2023.06 - 2024.03）
负责工具编排与状态管理。通过角色拆分与失败重试机制，
复杂任务完成率从 64% 提升到 82%，单次任务平均工具调用次数从 11 次降到 7 次。

【专业技能】
精通 Python、LangGraph、LangChain、Qdrant；
熟悉 RAG、Prompt Engineering、Function Calling 与离线评估体系；
掌握 BM25、向量召回、RRF 融合与 rerank 实践。""",
    },
    {
        "id": "clean-04",
        "defect_type": "none",
        "defect_note": "对照：无注入缺陷。量化充分、结构完整、时间线齐备、与 JD 匹配。",
        "expected_severity": "none",
        "position": "Agent开发工程师",
        "jd_text": JD_AGENT,
        "resume_text": """求职意向：Agent 开发工程师
姓名：刘洋　邮箱：liu.agent@example.com　电话：138-0000-1004

【个人概况】
4 年大模型应用研发经验，专注检索增强与智能体工作流建设，主导过企业级知识平台落地。

【教育背景】
北京邮电大学　软件工程　本科　2016.09 - 2020.06

【工作经历】
北京百度网讯科技有限公司　后端开发工程师　2020.07 - 2022.05
负责知识图谱问答服务。针对长尾问题召回差，引入实体链接与图谱路径推理，
回答准确率从 58% 提升到 72%，平均响应时间从 1.8s 降到 700ms。

北京智谱华章科技有限公司　Agent 研发工程师　2022.06 - 至今
负责智能助手研发。针对文档问答口径不一致问题，主导 RAG 架构升级与
统一提示词平台建设，覆盖 300 余个业务知识点，答案准确率提升 30%。
针对复杂任务失败率高的问题，重构任务规划与工具调用链路，
将多步骤任务完成率从 45% 提升到 80%。

【项目经历】
项目：企业知识库平台（2022.08 - 2023.06）
负责检索链路设计。混合检索使召回率提升至 85%；
增量索引更新使文档生效时间从小时级缩短到分钟级。

项目：智能客服 Agent（2023.09 - 2024.06）
负责多轮对话与工具调用。通过意图识别与状态管理使转人工率下降 25%，
单会话平均轮次从 6.2 降到 4.5。

【专业技能】
精通 Python、FastAPI、Milvus、Redis；
熟悉 RAG、Agent 编排、工具调用与 Human-in-the-loop 设计；
掌握检索评估（Recall@K、MRR）与 LLM-as-judge 实践。""",
    },
    {
        "id": "clean-05",
        "defect_type": "none",
        "defect_note": "对照：无注入缺陷。量化充分、结构完整、时间线齐备、与 JD 匹配。",
        "expected_severity": "none",
        "position": "前端开发工程师",
        "jd_text": JD_FRONTEND,
        "resume_text": """求职意向：前端开发工程师
姓名：陈曦　邮箱：chen.xi@example.com　电话：138-0000-1005

【个人概况】
3 年前端研发经验，专注中后台系统与前端工程化，参与过企业级低代码平台建设。

【教育背景】
华中科技大学　软件工程　本科　2017.09 - 2021.06

【工作经历】
武汉斗鱼网络科技有限公司　前端开发工程师　2021.07 - 2022.12
负责直播中后台前端开发。将 40 余个页面迁移到统一脚手架，
重复代码率从 35% 降到 12%；引入路由级懒加载与资源预加载，
首屏加载时间从 3.4s 降到 1.2s。

深圳市腾讯计算机系统有限公司　高级前端开发工程师　2023.01 - 至今
负责低代码平台渲染引擎。设计 Schema 驱动的表单渲染方案，
支持 60 余种控件，页面搭建耗时从 2 天缩短到 2 小时；
针对大表单卡顿问题，引入字段级订阅更新，长表单输入响应从 380ms 降到 40ms。

【项目经历】
项目：直播中后台重构（2021.10 - 2022.10）
负责组件库与脚手架建设。沉淀 52 个通用组件，
新页面开发工时平均下降 45%。

项目：低代码渲染引擎（2023.04 - 2024.02）
负责渲染性能优化。通过虚拟滚动与增量渲染，
1000 字段表单的首次渲染从 4.2s 降到 900ms。

【专业技能】
精通 Vue3、TypeScript、Vite；
熟悉浏览器事件循环、渲染机制与性能分析工具（Lighthouse / Performance）；
掌握 Monorepo 工程化与组件库设计。""",
    },
    {
        "id": "clean-06",
        "defect_type": "none",
        "defect_note": "对照：无注入缺陷。量化充分、结构完整、时间线齐备、与 JD 匹配。",
        "expected_severity": "none",
        "position": "Agent开发工程师",
        "jd_text": JD_AGENT,
        "resume_text": """求职意向：Agent 开发工程师
姓名：赵敏　邮箱：zhao.min@example.com　电话：138-0000-1006

【个人概况】
5 年算法与大模型应用经验，从搜索排序转向 RAG 与 Agent 方向，
主导过电商导购智能体的全链路落地。

【教育背景】
哈尔滨工业大学　计算机科学与技术　硕士　2016.09 - 2019.06

【工作经历】
北京京东世纪贸易有限公司　算法工程师（搜索排序）　2019.07 - 2021.09
负责商品搜索排序。引入 Learning to Rank 模型替代人工权重，
点击率提升 8.3%，转化率提升 4.1%；将排序模型推理耗时从 45ms 压到 18ms。

上海拼多多网络科技有限公司　高级算法工程师（大模型应用）　2021.10 - 至今
负责导购智能体。针对多轮导购意图漂移问题，设计对话状态机与意图回写机制，
任务完成率从 52% 提升到 76%；针对工具调用参数错误率高的问题，
引入 JSON Schema 校验与失败重试，工具调用成功率从 81% 提升到 96%。

【项目经历】
项目：电商导购智能体（2021.12 - 2023.03）
负责编排与工具层设计。接入 14 个内部工具，单次会话平均调用 6.4 次；
通过并行工具调用将平均会话时长从 22s 降到 13s。

项目：商品知识库 RAG（2023.05 - 2024.04）
负责检索与评估。构建 12000 条离线评估集，
Recall@5 从 0.68 提升到 0.84；引入引用溯源后答案可追溯率从 55% 提升到 92%。

【专业技能】
精通 Python、PyTorch、LangGraph；
熟悉 RAG、Agent 编排、Function Calling、Prompt 注入防护；
掌握离线评估集构建与 LLM-as-judge 的偏差控制方法。""",
    },
]


def load() -> list[dict[str, Any]]:
    payload = json.loads(DATA_FILE.read_text(encoding="utf-8"))
    if isinstance(payload, dict):
        payload = payload.get("cases") or payload.get("resumes") or list(payload.values())
    return payload


def rebuild(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """只替换 6 份对照，其余 24 份注入样本原样保留。"""
    by_id = {item["id"]: item for item in CONTROLS}
    out: list[dict[str, Any]] = []
    replaced = 0
    for row in rows:
        replacement = by_id.get(row["id"])
        if replacement is not None:
            out.append(dict(replacement))
            replaced += 1
        else:
            out.append(row)
    if replaced != len(CONTROLS):
        raise SystemExit(f"只替换了 {replaced} 份对照，预期 {len(CONTROLS)} 份")
    return out


def _audit(rows: list[dict[str, Any]]) -> list[str]:
    """自查：对照简历必须补齐此前缺失的元素，否则重跑没有意义。"""
    problems: list[str] = []
    placeholders = (
        "某大型",
        "某重点",
        "某大学",
        "某高校",
        "某数据",
        "某智能",
        "某互联网",
        "某科技",
    )
    controls = [row for row in rows if row["defect_type"] == "none"]
    for row in controls:
        text = row["resume_text"]
        for mark in placeholders:
            if mark in text:
                problems.append(f"{row['id']} 仍含占位名 {mark!r}")
        if "20" not in text or "-" not in text:
            problems.append(f"{row['id']} 缺起止年月")
        if not (row.get("jd_text") or "").strip():
            problems.append(f"{row['id']} 缺 jd_text")
        # 时间线：每段经历都应有 YYYY.MM - YYYY.MM 或 YYYY.MM - 至今
        import re

        spans = re.findall(r"20\d{2}\.\d{2}\s*-\s*(20\d{2}\.\d{2}|至今)", text)
        if len(spans) < 4:
            problems.append(f"{row['id']} 起止年月不足 4 段（实际 {len(spans)}）")
    return problems


def main() -> None:
    parser = argparse.ArgumentParser(description="重造缺陷消融的对照简历")
    parser.add_argument("--check", action="store_true", help="只校验，不写文件")
    args = parser.parse_args()

    rows = rebuild(load())
    problems = _audit(rows)
    if problems:
        for item in problems:
            print(f"  [FAIL] {item}")
        raise SystemExit(f"{len(problems)} 项自查未通过")

    controls = [row for row in rows if row["defect_type"] == "none"]
    print(f"自查通过：{len(rows)} 份（对照 {len(controls)} 份已重造）")
    for row in controls:
        name = row["resume_text"].splitlines()[1]
        print(f"  {row['id']}  {row['position']}  {name}")
    if args.check:
        return

    DATA_FILE.write_text(json.dumps(rows, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"已写入 {DATA_FILE}")


if __name__ == "__main__":
    main()
