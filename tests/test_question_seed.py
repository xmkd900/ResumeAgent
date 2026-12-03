from collections import Counter

from sqlalchemy import func, select

from app.models import InterviewQuestion
from app.services.question_seed import load_seed_dir, upsert_questions


def test_seed_files_contract():
    seeds = load_seed_dir()
    by_domain = Counter(seed.domain for seed in seeds)

    # 题库规模下限：太少会导致面试重复出题、复查选不到变体题
    assert len(seeds) >= 300
    assert by_domain >= Counter(
        {
            "backend": 100,
            "frontend": 70,
            "agent": 50,
            "common": 30,
        }
    )

    # 每个能力项至少 3 道：成长闭环要靠同能力项的变体题复查
    per_competency = Counter((seed.domain, seed.competency) for seed in seeds)
    thin = {key: count for key, count in per_competency.items() if count < 3}
    assert not thin, f"能力项题目不足 3 道：{thin}"

    for seed in seeds:
        assert seed.rubric.get("must"), seed.content
        assert len(seed.expected_points) >= 2, seed.content
        assert len(seed.content) >= 8


def test_seed_import_is_idempotent(db_session):
    seeds = load_seed_dir()

    first = upsert_questions(db_session, seeds)
    assert first.created == len(seeds)
    assert first.updated == 0

    second = upsert_questions(db_session, seeds)
    assert second.created == 0
    assert second.updated == 0
    assert second.unchanged == len(seeds)

    total = db_session.scalar(select(func.count()).select_from(InterviewQuestion))
    assert total == len(seeds)

    sample = db_session.scalar(
        select(InterviewQuestion).where(InterviewQuestion.domain == "backend")
    )
    assert sample is not None
    assert sample.source == "manual"
    assert sample.status == "published"
    assert sample.version == 1


def test_seed_update_bumps_version(db_session):
    seeds = load_seed_dir()
    upsert_questions(db_session, seeds)

    original = seeds[0]
    changed = original.model_copy(
        update={"expected_points": [*original.expected_points, "补充要点"]}
    )
    result = upsert_questions(db_session, [changed])

    assert result.updated == 1
    row = db_session.scalar(
        select(InterviewQuestion).where(
            InterviewQuestion.domain == changed.domain,
            InterviewQuestion.content == changed.content,
        )
    )
    assert row is not None
    assert row.version == 2
    assert "补充要点" in row.expected_points
