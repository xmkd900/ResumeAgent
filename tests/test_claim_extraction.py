import json

import pytest
from sqlalchemy import func, select

from app.core.config import settings
from app.llm.client import LLMResponse
from app.models import Resume, ResumeClaim, User
from app.schemas.interview import ClaimDraft
from app.services.claim_extraction import (
    ClaimExtractionError,
    extract_claims,
    sync_claims,
)


def claim_payload() -> dict:
    return {
        "claims": [
            {
                "claim_type": "project",
                "title": "订单系统",
                "evidence_quote": "负责订单系统开发，使用 MySQL 与 Redis。",
                "tech_tags": ["MySQL", "Redis", "Kafka"],
                "metrics": {"orders_per_day": 800},
                "role": "后端开发",
                "confidence": 0.9,
            },
            {
                "claim_type": "skill",
                "title": "Kubernetes",
                "evidence_quote": "精通 Kubernetes 和容器编排。",
                "tech_tags": ["Kubernetes"],
                "confidence": 0.8,
            },
        ]
    }


def test_extract_claims_drops_unverifiable_evidence(monkeypatch):
    monkeypatch.setattr(settings, "LLM_API_KEY", "test-key")
    monkeypatch.setattr(settings, "LLM_MOCK", False)

    def fake_chat(messages, *, max_tokens, **kwargs):
        return LLMResponse(
            content=json.dumps(claim_payload(), ensure_ascii=False),
            finish_reason="stop",
            model="fake-model",
        )

    monkeypatch.setattr("app.services.claim_extraction.chat", fake_chat)

    claims = extract_claims(
        "负责订单系统开发，使用 MySQL 与 Redis。\n"
        "参与支付对账流程，处理日均 800 单。"
    )

    assert len(claims) == 1
    assert claims[0].title == "订单系统"
    assert claims[0].tech_tags == ["MySQL", "Redis"]
    assert "Kubernetes" not in claims[0].tech_tags


def test_extract_claims_retries_invalid_json(monkeypatch):
    monkeypatch.setattr(settings, "LLM_API_KEY", "test-key")
    monkeypatch.setattr(settings, "LLM_MOCK", False)
    calls: list[int] = []

    def fake_chat(messages, *, max_tokens, **kwargs):
        calls.append(max_tokens)
        if len(calls) == 1:
            return LLMResponse(content="不是 JSON", finish_reason="stop", model="fake")
        return LLMResponse(
            content=json.dumps(claim_payload(), ensure_ascii=False),
            finish_reason="stop",
            model="fake",
        )

    monkeypatch.setattr("app.services.claim_extraction.chat", fake_chat)

    claims = extract_claims("负责订单系统开发，使用 MySQL 与 Redis。")
    assert len(claims) == 1
    assert calls == [1800, 2500]


def test_extract_claims_requires_key(monkeypatch):
    monkeypatch.setattr(settings, "LLM_API_KEY", "")
    monkeypatch.setattr(settings, "LLM_MOCK", False)

    with pytest.raises(ClaimExtractionError) as exc:
        extract_claims("负责订单系统开发，使用 MySQL 与 Redis。")

    assert exc.value.status_code == 503


def test_sync_claims_is_idempotent(db_session):
    user = User(username="claim_user", password_hash="x")
    db_session.add(user)
    db_session.commit()
    resume = Resume(
        user_id=user.id,
        filename="resume.pdf",
        file_path="unused.pdf",
        file_size=10,
        parse_status="done",
        raw_text="负责订单系统开发，使用 MySQL 与 Redis。",
    )
    db_session.add(resume)
    db_session.commit()

    draft = ClaimDraft(
        claim_type="project",
        title="订单系统",
        evidence_quote="负责订单系统开发，使用 MySQL 与 Redis。",
        tech_tags=["MySQL", "Redis"],
        metrics={"orders_per_day": 800},
        role="后端开发",
        confidence=0.9,
    )

    first = sync_claims(db_session, resume.id, [draft])
    first_id = first[0].id
    second = sync_claims(db_session, resume.id, [draft])

    assert len(second) == 1
    assert second[0].id == first_id
    assert db_session.scalar(select(func.count()).select_from(ResumeClaim)) == 1


def test_claims_api_extract_and_list(client, db_session, monkeypatch):
    username = "claims_api_user"
    password = "pass12345"
    response = client.post(
        "/api/v1/auth/register",
        json={"username": username, "password": password},
    )
    assert response.status_code == 201
    token = client.post(
        "/api/v1/auth/login",
        json={"username": username, "password": password},
    ).json()["access_token"]
    headers = {"Authorization": f"Bearer {token}"}

    user = db_session.scalar(select(User).where(User.username == username))
    resume = Resume(
        user_id=user.id,
        filename="claims.pdf",
        file_path="unused.pdf",
        file_size=10,
        parse_status="done",
        raw_text="负责订单系统开发，使用 MySQL 与 Redis。",
    )
    db_session.add(resume)
    db_session.commit()

    draft = ClaimDraft(
        claim_type="project",
        title="订单系统",
        evidence_quote="负责订单系统开发，使用 MySQL 与 Redis。",
        tech_tags=["MySQL", "Redis"],
        confidence=0.9,
    )
    monkeypatch.setattr(
        "app.api.v1.resumes.extract_claims",
        lambda text: [draft],
    )

    extracted = client.post(
        f"/api/v1/resumes/{resume.id}/claims/extract",
        headers=headers,
    )
    assert extracted.status_code == 200, extracted.text
    assert extracted.json()[0]["title"] == "订单系统"

    listed = client.get(f"/api/v1/resumes/{resume.id}/claims", headers=headers)
    assert listed.status_code == 200
    assert len(listed.json()) == 1
    assert listed.json()[0]["tech_tags"] == ["MySQL", "Redis"]

    # 列表要带 claim_count，前端据此提示"还没提取要点"
    resumes = client.get("/api/v1/resumes", headers=headers).json()
    row = next(item for item in resumes["items"] if item["id"] == resume.id)
    assert row["claim_count"] == 1
