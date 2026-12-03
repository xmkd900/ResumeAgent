"""导入知识库（kb_document + kb_chunk）。

用法：
    uv run python scripts/seed_knowledge_base.py --dry-run
    uv run python scripts/seed_knowledge_base.py
    uv run python scripts/seed_knowledge_base.py --file src/app/seed/kb/rag.json

为什么单独一个脚本：知识库与题库是两类数据，题库的 rubric 用于判卷，
知识库的 answer 用于讲解。混在一个脚本里容易把「讲解」误当成「评分标准」。
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.session import SessionLocal
from app.models import KbChunk, KbDocument

KB_DIR = Path(__file__).resolve().parents[1] / "src" / "app" / "seed" / "kb"

# 质量门槛：低于这些值的条目说明内容单薄，属于「数据问题」而不是代码问题
MIN_ANSWER_CHARS = 80
MIN_QUESTION_CHARS = 8
MIN_TAGS = 2


class KbSeedError(Exception):
    """种子内容不合规。"""


def load_files(path: Path | None) -> list[tuple[Path, dict]]:
    files = [path] if path else sorted(KB_DIR.glob("*.json"))
    if not files:
        raise KbSeedError(f"没有找到知识库文件：{KB_DIR}")
    loaded: list[tuple[Path, dict]] = []
    for file in files:
        try:
            data = json.loads(file.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            raise KbSeedError(f"{file.name}: JSON 解析失败 - {exc}") from exc
        loaded.append((file, data))
    return loaded


def validate(file: Path, data: dict) -> None:
    """逐条检查，报错要指出文件与序号，便于定位。"""
    title = str(data.get("title") or "").strip()
    source = str(data.get("source") or "").strip()
    if not title or not source:
        raise KbSeedError(f"{file.name}: 缺少 title 或 source")
    chunks = data.get("chunks") or []
    if not chunks:
        raise KbSeedError(f"{file.name}: chunks 为空")

    seen: set[str] = set()
    for index, chunk in enumerate(chunks, 1):
        question = str(chunk.get("question") or "").strip()
        answer = str(chunk.get("answer") or "").strip()
        tags = [str(tag).strip() for tag in (chunk.get("tags") or []) if str(tag).strip()]

        if len(question) < MIN_QUESTION_CHARS:
            raise KbSeedError(f"{file.name}#{index}: question 太短")
        if len(answer) < MIN_ANSWER_CHARS:
            raise KbSeedError(
                f"{file.name}#{index}: answer 只有 {len(answer)} 字"
                f"（要求 ≥{MIN_ANSWER_CHARS}，需含机制/边界/误区）"
            )
        if len(tags) < MIN_TAGS:
            raise KbSeedError(f"{file.name}#{index}: tags 少于 {MIN_TAGS} 个")
        if question in seen:
            raise KbSeedError(f"{file.name}#{index}: 同专题内 question 重复")
        if "TODO" in answer or "待补充" in answer:
            raise KbSeedError(f"{file.name}#{index}: 含占位内容")
        seen.add(question)


def upsert_document(db: Session, data: dict) -> tuple[KbDocument, int, int]:
    """按 title 幂等写入；返回 (文档, 新增条目数, 更新条目数)。"""
    title = str(data["title"]).strip()
    document = db.scalar(select(KbDocument).where(KbDocument.title == title))
    if document is None:
        document = KbDocument(
            title=title,
            source=str(data["source"]).strip(),
            source_url=(str(data.get("source_url") or "").strip() or None),
            version=str(data.get("version") or "v1"),
            status=str(data.get("status") or "published"),
            chunk_count=0,
        )
        db.add(document)
        db.flush()
    else:
        document.source = str(data["source"]).strip()
        document.source_url = (str(data.get("source_url") or "").strip() or None)
        document.version = str(data.get("version") or "v1")
        document.status = str(data.get("status") or "published")

    created = updated = 0
    chunks = data["chunks"]
    for index, chunk in enumerate(chunks, 1):
        question = str(chunk["question"]).strip()
        answer = str(chunk["answer"]).strip()
        tags = [str(tag).strip() for tag in chunk.get("tags") or [] if str(tag).strip()]
        row = db.scalar(
            select(KbChunk).where(
                KbChunk.document_id == document.id, KbChunk.chunk_index == index
            )
        )
        if row is None:
            db.add(
                KbChunk(
                    document_id=document.id,
                    chunk_index=index,
                    question=question,
                    answer=answer,
                    tags=tags,
                    enabled=True,
                )
            )
            created += 1
        else:
            changed = (row.question, row.answer, list(row.tags or [])) != (
                question,
                answer,
                tags,
            )
            row.question = question
            row.answer = answer
            row.tags = tags
            row.enabled = True
            if changed:
                updated += 1

    # 文件里条目变少时，把多余的 chunk 停用而不是删除（保留已引用的记录）
    stale = list(
        db.scalars(
            select(KbChunk).where(
                KbChunk.document_id == document.id, KbChunk.chunk_index > len(chunks)
            )
        ).all()
    )
    for row in stale:
        row.enabled = False

    document.chunk_count = len(chunks)
    db.flush()
    return document, created, updated


def main() -> int:
    parser = argparse.ArgumentParser(description="导入知识库种子")
    parser.add_argument("--file", type=Path, default=None, help="只导入单个 JSON 文件")
    parser.add_argument("--dry-run", action="store_true", help="只校验，不写库")
    args = parser.parse_args()

    try:
        files = load_files(args.file)
        for path, data in files:
            validate(path, data)
    except KbSeedError as exc:
        print(f"[kb] 校验失败：{exc}", file=sys.stderr)
        return 2

    total_chunks = sum(len(data["chunks"]) for _, data in files)
    print(f"[kb] 校验通过：{len(files)} 个专题、{total_chunks} 条问答")
    for path, data in files:
        print(f"  · {data['title']}（{len(data['chunks'])} 条）· {data['source']}")

    if args.dry_run:
        print("[kb] dry-run，不写数据库")
        return 0

    db = SessionLocal()
    try:
        created = updated = 0
        for _, data in files:
            _, c, u = upsert_document(db, data)
            created += c
            updated += u
        db.commit()
        doc_count = len(list(db.scalars(select(KbDocument.id)).all()))
        chunk_count = len(list(db.scalars(select(KbChunk.id)).all()))
        print(
            f"[kb] 完成：新增 {created} 条、更新 {updated} 条；"
            f"共 {doc_count} 个专题、{chunk_count} 条问答"
        )
    finally:
        db.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
