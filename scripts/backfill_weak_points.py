"""回填历史面试的薄弱点。

v1.9 之前结束的面试没有沉淀过 weak_point，成长页会空着。
这个脚本按"只补缺失、不动已有"的模式跑一遍，可重复执行。

用法：
    uv run python scripts/backfill_weak_points.py --dry-run
    uv run python scripts/backfill_weak_points.py
"""

import argparse

from sqlalchemy import select

from app.db.session import SessionLocal
from app.models import InterviewSession
from app.services.growth import sync_from_interview
from app.services.interview_engine import turns_of


def main() -> None:
    parser = argparse.ArgumentParser(description="回填历史面试的薄弱点")
    parser.add_argument("--dry-run", action="store_true", help="只打印，不提交")
    args = parser.parse_args()

    db = SessionLocal()
    try:
        sessions = list(
            db.scalars(
                select(InterviewSession)
                .where(InterviewSession.status == "finished")
                .order_by(InterviewSession.id)
            ).all()
        )
        print(f"# 待扫描已完成会话 {len(sessions)} 场（dry_run={args.dry_run}）")
        created_total = 0
        for session in sessions:
            turns = turns_of(db, session.id)
            result = sync_from_interview(
                db, session, turns, count_relapse=False
            )
            created_total += result["created"]
            if result["created"]:
                print(
                    f"session {session.id}（{session.position}）：新增 {result['created']} 个薄弱点",
                    flush=True,
                )
        if args.dry_run:
            db.rollback()
            print(f"# dry-run：将新增 {created_total} 个薄弱点，已回滚")
        else:
            db.commit()
            print(f"# 完成：新增 {created_total} 个薄弱点")
    finally:
        db.close()


if __name__ == "__main__":
    main()
