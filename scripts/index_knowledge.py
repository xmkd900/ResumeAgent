"""建立知识库向量索引（Qdrant `kb_chunks`）。

用法：
    uv run python scripts/index_knowledge.py --stats
    uv run python scripts/index_knowledge.py --rebuild

与 `index_questions.py` 的区别：题库索引用于「找题」，知识库索引用于「找讲解」。
两者落在不同的 collection，互不影响。
"""

from __future__ import annotations

import argparse
import sys

from app.core.config import settings
from app.db.session import SessionLocal
from app.services import embedding, knowledge, vector_store


def main() -> int:
    parser = argparse.ArgumentParser(description="知识库向量索引")
    parser.add_argument("--rebuild", action="store_true", help="先删除再全量重建（默认）")
    parser.add_argument("--keep", action="store_true", help="保留旧索引，增量 upsert")
    parser.add_argument("--stats", action="store_true", help="只打印状态")
    args = parser.parse_args()

    client = vector_store.get_client()
    if client is None:
        print(f"[kb-index] 无法连接 Qdrant（{settings.QDRANT_URL}）", file=sys.stderr)
        return 2

    name = settings.QDRANT_KB_COLLECTION
    exists = name in {item.name for item in client.get_collections().collections}
    if args.stats:
        count = int(client.count(name).count) if exists else 0
        print(f"[kb-index] collection={name} exists={exists} points={count}")
        print(f"[kb-index] model={settings.EMBEDDING_MODEL} floor={settings.VECTOR_MIN_SCORE}")
        print(f"[kb-index] embedding={embedding.describe()}")
        return 0

    db = SessionLocal()
    try:
        result = knowledge.index_chunks(db, rebuild=not args.keep)
    except vector_store.VectorStoreError as exc:
        print(f"[kb-index] 失败：{exc}", file=sys.stderr)
        return 2
    finally:
        db.close()

    print(f"[kb-index] 完成：{result['indexed']} 条写入 {result['collection']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
