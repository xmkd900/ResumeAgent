"""建立题库向量索引（Qdrant）。

用法：
    uv run python scripts/index_questions.py --stats      # 只看索引状态
    uv run python scripts/index_questions.py --rebuild    # 全量重建（默认）
    uv run python scripts/index_questions.py --keep       # 增量 upsert，不删旧索引

首次运行会下载 embedding 模型（约 100MB）。国内网络建议先设镜像：
    HF_ENDPOINT=https://hf-mirror.com uv run python scripts/index_questions.py --rebuild

注意：索引只是派生数据。题库改动（新增/修改题目）后需要重建，
否则向量召回会漏掉新题——但 BM25F 仍能检索到它们。
"""

from __future__ import annotations

import argparse
import sys

from app.core.config import settings
from app.db.session import SessionLocal
from app.services import embedding, vector_store


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="题库向量索引（Qdrant）")
    parser.add_argument(
        "--rebuild", action="store_true", help="先删除再全量重建（默认行为）"
    )
    parser.add_argument("--keep", action="store_true", help="保留旧索引，增量 upsert")
    parser.add_argument("--stats", action="store_true", help="只打印索引状态，不写入")
    return parser


def main() -> int:
    args = build_parser().parse_args()

    client = vector_store.get_client()
    if client is None:
        print(f"[index] 无法连接 Qdrant（{settings.QDRANT_URL}）", file=sys.stderr)
        return 2

    name = settings.QDRANT_COLLECTION
    if args.stats:
        exists = name in {item.name for item in client.get_collections().collections}
        count = int(client.count(name).count) if exists else 0
        print(f"[index] collection={name} exists={exists} points={count}")
        print(f"[index] embedding={embedding.describe()}")
        print(f"[index] vector_search_enabled={settings.ENABLE_VECTOR_SEARCH}")
        return 0

    db = SessionLocal()
    try:
        result = vector_store.index_questions(db, rebuild=not args.keep)
    except vector_store.VectorStoreError as exc:
        print(f"[index] 失败：{exc}", file=sys.stderr)
        return 2
    finally:
        db.close()

    print(f"[index] 完成：{result['indexed']} 道题写入 {result['collection']}")
    if not settings.ENABLE_VECTOR_SEARCH:
        print(
            "[index] 注意：ENABLE_VECTOR_SEARCH=false，向量检索尚未启用。\n"
            "         在 .env 里改为 true 后重启后端，才会在 BM25 无结果时补位。"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
