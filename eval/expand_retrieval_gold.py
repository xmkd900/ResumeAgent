"""把检索金标从 37 条扩到 78 条：只追加，不改动原有 37 条。

为什么这么扩（口径写清楚，避免自欺）：
- 原有 37 条是早期凭经验写的，20 条 gold 不足以判定 RRF 与 BM25F 的差异
  （配对符号检验 p=0.172，20 条里 10 条打平）。
- 新增条目**按候选人的自然提问方式撰写**，再映射到题库中真实存在的能力项；
  不从题库题面改写，避免把检索结果直接抄成查询（那会虚高召回）。
- 每条都校验 gold_competencies 必须是数据库里真实存在的能力项名，
  否则 cap 会算成 0，静默拉低召回。
- 静默期说明：撰写时已浏览过题库能力项清单，无法做到完全盲写。
  这是本次扩充的方法学局限，已写进 EVAL.md。

用法：
    uv run python -m eval.expand_retrieval_gold          # 写入并校验
    uv run python -m eval.expand_retrieval_gold --check   # 只校验不写
"""

from __future__ import annotations

import argparse
import json
from typing import Any

from sqlalchemy import select

from app.db.session import SessionLocal
from app.models import InterviewQuestion
from eval.common import DATA_DIR, VALID_DOMAINS, VALID_KINDS

GOLD_FILE = DATA_DIR / "retrieval_gold.jsonl"

# 每条 = (kind, domain, query, gold_competencies)
NEW_CASES: list[tuple[str, str, str, list[str]]] = [
    # ---------------- gold / backend ----------------
    ("gold", "backend", "索引失效的常见原因有哪些", ["联合索引"]),
    ("gold", "backend", "B+ 树和 B 树在范围查询上的差异", ["索引结构"]),
    ("gold", "backend", "数据库死锁是怎么产生的，线上怎么排查", ["锁", "锁机制"]),
    ("gold", "backend", "CAS 的 ABA 问题怎么解决", ["CAS"]),
    ("gold", "backend", "synchronized 和 ReentrantLock 有什么区别", ["锁机制", "AQS"]),
    ("gold", "backend", "JMM 的可见性是怎么保证的", ["JVM 内存模型"]),
    ("gold", "backend", "G1 和 CMS 的回收策略有什么不同", ["垃圾收集器"]),
    ("gold", "backend", "TCP 粘包是怎么产生的，怎么解决", ["TCP 粘包"]),
    ("gold", "backend", "服务端 TIME_WAIT 太多说明什么", ["TIME_WAIT"]),
    ("gold", "backend", "epoll 和 select 的区别", ["IO 多路复用与零拷贝"]),
    ("gold", "backend", "分布式 ID 有哪些生成方案", ["分布式 ID"]),
    ("gold", "backend", "Redis 持久化 RDB 和 AOF 怎么选", ["持久化"]),
    ("gold", "backend", "Spring 循环依赖是怎么解决的", ["Bean 生命周期与循环依赖"]),
    ("gold", "backend", "消息的顺序消费怎么保证", ["顺序与延迟消息"]),
    ("gold", "backend", "消费端堆积了几百万条消息怎么处理", ["消费与堆积"]),
    # ---------------- gold / frontend ----------------
    ("gold", "frontend", "ref 和 reactive 有什么区别", ["响应式原理"]),
    ("gold", "frontend", "Vue 里怎么实现跨层级传值", ["组件通信"]),
    ("gold", "frontend", "useEffect 和 useLayoutEffect 的区别", ["副作用"]),
    ("gold", "frontend", "Tree Shaking 为什么没生效", ["Tree Shaking"]),
    ("gold", "frontend", "webpack 构建太慢怎么优化", ["构建工具"]),
    ("gold", "frontend", "移动端 1px 边框怎么处理", ["移动端适配"]),
    ("gold", "frontend", "flex 布局的常用属性有哪些", ["布局"]),
    ("gold", "frontend", "长列表虚拟滚动怎么实现", ["列表渲染"]),
    ("gold", "frontend", "重排和重绘怎么区分", ["渲染性能"]),
    ("gold", "frontend", "z-index 为什么不管用", ["层叠上下文"]),
    ("gold", "frontend", "TypeScript 泛型约束怎么写", ["泛型与工具类型"]),
    # ---------------- gold / agent ----------------
    ("gold", "agent", "RAG 的 chunk 应该怎么切", ["切分"]),
    ("gold", "agent", "embedding 模型怎么选型", ["Tokenizer 与 Embedding"]),
    ("gold", "agent", "Transformer 的注意力机制是什么", ["Transformer"]),
    ("gold", "agent", "temperature 和 top_p 怎么调", ["采样参数"]),
    ("gold", "agent", "检索之后还需要 rerank 吗", ["检索进阶"]),
    ("gold", "agent", "多 Agent 之间怎么分工协作", ["编排模式"]),
    ("gold", "agent", "哪些环节应该让人工确认", ["人工介入"]),
    ("gold", "agent", "Agent 的调用成本怎么降下来", ["成本控制"]),
    ("gold", "agent", "怎么防止文档里的 prompt 注入", ["Prompt 注入"]),
    ("gold", "agent", "怎么让模型稳定输出 JSON", ["Prompt 设计"]),
    ("gold", "agent", "怎么给 Agent 建一套评估集", ["评估体系"]),
    ("gold", "agent", "RAG 的引用怎么做溯源", ["引用与评估"]),
    ("gold", "agent", "工具调用的参数为什么要校验", ["Function Calling"]),
    ("gold", "agent", "工具一直失败，Agent 怎么止损", ["工具可靠性"]),
    ("gold", "agent", "上下文太长怎么压缩", ["上下文管理"]),
    ("gold", "agent", "模型编造了不存在的内容怎么降低", ["幻觉"]),
    ("gold", "agent", "LangGraph 的状态图怎么设计", ["状态图"]),
    ("gold", "agent", "进程重启后工作流怎么恢复", ["中断恢复"]),
    ("gold", "agent", "Agent 要记录哪些 trace 才能复盘", ["可观测"]),
    ("gold", "agent", "反思机制什么时候有效", ["自我纠错"]),
    # ---------------- gold / common ----------------
    ("gold", "common", "请先做一个自我介绍", ["自我介绍"]),
    ("gold", "common", "你的职业规划是什么", ["职业规划"]),
    ("gold", "common", "项目里最难的地方是什么", ["项目复盘"]),
    # ---------------- colloquial ----------------
    ("colloquial", "backend", "服务突然 OOM 了从哪查", ["JVM 内存模型", "性能诊断"]),
    ("colloquial", "frontend", "页面滚动特别卡是怎么回事", ["渲染性能", "性能优化"]),
    ("colloquial", "frontend", "打包出来的文件太大了怎么办", ["构建工具", "Tree Shaking"]),
    ("colloquial", "agent", "模型回答得太啰嗦了", ["Prompt 设计"]),
    # ---------------- noise ----------------
    ("noise", "backend", "photoshop 怎么抠图", []),
    ("noise", "frontend", "git rebase 和 merge 有什么区别", []),
    ("noise", "agent", "如何做一杯手冲咖啡", []),
]


def _existing() -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    with GOLD_FILE.open("r", encoding="utf-8") as handle:
        for raw in handle:
            line = raw.strip()
            if line:
                rows.append(json.loads(line))
    return rows


def _competencies() -> set[str]:
    db = SessionLocal()
    try:
        return {
            name for (name,) in db.execute(select(InterviewQuestion.competency).distinct()).all()
        }
    finally:
        db.close()


def validate() -> list[str]:
    """校验金标：能力项必须真实存在，否则 cap=0 会静默拉低召回。"""
    known = _competencies()
    problems: list[str] = []
    for kind, domain, query, gold in NEW_CASES:
        if kind not in VALID_KINDS:
            problems.append(f"非法 kind={kind}: {query}")
        if domain not in VALID_DOMAINS:
            problems.append(f"非法 domain={domain}: {query}")
        if not query.strip():
            problems.append("空 query")
        for name in gold:
            if name not in known:
                problems.append(f"能力项不存在 {name!r}: {query}")
        if kind == "noise" and gold:
            problems.append(f"noise 不该有金标: {query}")
        if kind in {"gold", "colloquial"} and not gold:
            problems.append(f"{kind} 必须有金标: {query}")
    return problems


def merge() -> list[dict[str, Any]]:
    """原有条目原样保留，追加新条目；按 (kind, query) 去重。"""
    rows = _existing()
    seen = {(row["kind"], row["query"]) for row in rows}
    for kind, domain, query, gold in NEW_CASES:
        if (kind, query) in seen:
            continue
        rows.append(
            {
                "kind": kind,
                "domain": domain,
                "query": query,
                "gold_competencies": list(gold),
            }
        )
        seen.add((kind, query))
    return rows


def main() -> None:
    parser = argparse.ArgumentParser(description="扩充检索金标集")
    parser.add_argument("--check", action="store_true", help="只校验，不写文件")
    args = parser.parse_args()

    problems = validate()
    if problems:
        for item in problems:
            print(f"  [FAIL] {item}")
        raise SystemExit(f"{len(problems)} 条金标有问题，未写入")

    rows = merge()
    print(f"校验通过：{len(rows)} 条（原有 {len(_existing())} 条 + 新增 {len(NEW_CASES)} 条）")
    if args.check:
        return

    with GOLD_FILE.open("w", encoding="utf-8") as handle:
        for row in rows:
            handle.write(json.dumps(row, ensure_ascii=False) + "\n")
    print(f"已写入 {GOLD_FILE}")

    counts: dict[str, int] = {}
    for row in rows:
        counts[row["kind"]] = counts.get(row["kind"], 0) + 1
    print("分布：" + "、".join(f"{k} {v}" for k, v in sorted(counts.items())))


if __name__ == "__main__":
    main()
