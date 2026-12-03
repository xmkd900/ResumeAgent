import json
from datetime import datetime, timedelta

import pytest
from docx import Document
from sqlalchemy import select

from app.core.config import settings
from app.llm.client import LLMError as ClientError
from app.llm.client import LLMResponse, get_client
from app.models import Resume, User
from app.schemas.resume import DiagnosisResult, DimensionScore, IssueOut
from app.services.diagnosis import (
    DiagnosisError,
    _extract_json_object,
    _sanitize_quotes,
    run_diagnosis,
)
from app.services.parser import (
    ParseError,
    normalize,
    parse_file,
    parse_resume_task,
    recover_stale_pending,
    split_sections,
)


def register_and_login(client, username: str) -> dict[str, str]:
    response = client.post(
        "/api/v1/auth/register",
        json={"username": username, "password": "pass12345"},
    )
    assert response.status_code == 201, response.text
    response = client.post(
        "/api/v1/auth/login",
        json={"username": username, "password": "pass12345"},
    )
    assert response.status_code == 200, response.text
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


def fixed_result() -> DiagnosisResult:
    return DiagnosisResult(
        overall_score=80,
        summary="结构清晰，成果量化不足。",
        dimension_scores=[
            DimensionScore(name="项目深度", score=82),
            DimensionScore(name="技术广度", score=78),
            DimensionScore(name="表达结构", score=85),
            DimensionScore(name="成果量化", score=66),
            DimensionScore(name="岗位匹配", score=80),
        ],
        issues=[
            IssueOut(
                type="quantification",
                severity="high",
                dimension="成果量化",
                quote="负责订单系统开发。",
                problem="缺少结果指标。",
                rewritten="主导订单系统优化，P99 从 820ms 降至 210ms。",
            )
        ],
    )


def test_upload_creates_pending_resume(client, monkeypatch, tmp_path):
    calls: list[int] = []
    monkeypatch.setattr("app.api.v1.resumes.parse_resume_task", lambda resume_id: calls.append(resume_id))
    monkeypatch.setattr(settings, "UPLOAD_DIR", str(tmp_path / "uploads"))
    headers = register_and_login(client, "upload_user")

    response = client.post(
        "/api/v1/resumes/upload",
        headers=headers,
        files={"file": ("resume.pdf", b"%PDF-1.4 dummy resume", "application/pdf")},
    )
    assert response.status_code == 201, response.text
    data = response.json()
    assert data["parse_status"] == "pending"
    assert data["file_size"] > 0
    assert data["latest_report"] is None
    assert calls == [data["id"]]

    detail = client.get(f"/api/v1/resumes/{data['id']}", headers=headers)
    assert detail.status_code == 200
    assert detail.json()["filename"] == "resume.pdf"


def test_upload_rejects_unsupported_type(client):
    headers = register_and_login(client, "upload_bad_user")
    response = client.post(
        "/api/v1/resumes/upload",
        headers=headers,
        files={"file": ("resume.txt", b"hello", "text/plain")},
    )
    assert response.status_code == 415


def test_diagnose_persists_report_and_latest_score(client, db_session, monkeypatch, tmp_path):
    headers = register_and_login(client, "diagnose_user")
    user = db_session.scalar(select(User).where(User.username == "diagnose_user"))

    resume = Resume(
        user_id=user.id,
        filename="backend.pdf",
        file_path=str(tmp_path / "backend.pdf"),
        file_size=1024,
        parse_status="done",
        raw_text="项目经历\n负责订单系统开发。\n技能\nJava、MySQL、Redis",
    )
    db_session.add(resume)
    db_session.commit()
    resume_id = resume.id

    monkeypatch.setattr(
        "app.api.v1.resumes.run_diagnosis",
        lambda text, jd_text: (fixed_result(), "fake-model"),
    )

    response = client.post(
        f"/api/v1/resumes/{resume_id}/diagnose",
        headers=headers,
        json={"jd_text": "后端开发工程师"},
    )
    assert response.status_code == 200, response.text
    report = response.json()
    assert report["resume_id"] == resume_id
    assert report["has_jd"] is True
    assert report["overall_score"] == 80
    assert len(report["dimension_scores"]) == 5
    assert len(report["issues"]) == 1

    listing = client.get("/api/v1/resumes", headers=headers).json()
    assert listing["total"] == 1
    assert listing["items"][0]["latest_report"]["overall_score"] == 80

    reports = client.get(f"/api/v1/resumes/{resume_id}/reports", headers=headers).json()
    assert reports["total"] == 1
    assert reports["items"][0]["summary"] == "结构清晰，成果量化不足。"


def test_diagnose_rejects_unparsed_resume(client, db_session):
    headers = register_and_login(client, "pending_user")
    user = db_session.scalar(select(User).where(User.username == "pending_user"))
    resume = Resume(
        user_id=user.id,
        filename="pending.pdf",
        file_path="unused.pdf",
        file_size=10,
        parse_status="pending",
    )
    db_session.add(resume)
    db_session.commit()

    response = client.post(
        f"/api/v1/resumes/{resume.id}/diagnose",
        headers=headers,
        json={},
    )
    assert response.status_code == 409


def test_resume_isolation_between_users(client, db_session, tmp_path):
    headers_a = register_and_login(client, "owner_a")
    headers_b = register_and_login(client, "owner_b")
    user_a = db_session.scalar(select(User).where(User.username == "owner_a"))
    resume = Resume(
        user_id=user_a.id,
        filename="private.pdf",
        file_path=str(tmp_path / "private.pdf"),
        file_size=10,
        parse_status="done",
        raw_text="私有简历内容" * 20,
    )
    db_session.add(resume)
    db_session.commit()

    assert client.get(f"/api/v1/resumes/{resume.id}", headers=headers_b).status_code == 404
    assert client.get(f"/api/v1/resumes/{resume.id}/reports", headers=headers_b).status_code == 404
    assert (
        client.post(f"/api/v1/resumes/{resume.id}/diagnose", headers=headers_b, json={}).status_code
        == 404
    )
    assert client.get(f"/api/v1/resumes/{resume.id}", headers=headers_a).status_code == 200


def test_parse_failure_writes_reason(db_session, session_factory, monkeypatch, tmp_path):
    user = User(username="parse_user", password_hash="x")
    db_session.add(user)
    db_session.commit()

    file_path = tmp_path / "broken.pdf"
    file_path.write_bytes(b"%PDF-1.4 broken")
    resume = Resume(
        user_id=user.id,
        filename="broken.pdf",
        file_path=str(file_path),
        file_size=file_path.stat().st_size,
        parse_status="pending",
    )
    db_session.add(resume)
    db_session.commit()
    resume_id = resume.id

    def boom(_path):
        raise ParseError("未提取到有效文本")

    monkeypatch.setattr("app.services.parser.parse_file", boom)
    parse_resume_task(resume_id, session_factory)

    db_session.expire_all()
    refreshed = db_session.get(Resume, resume_id)
    assert refreshed.parse_status == "failed"
    assert "未提取到有效文本" in refreshed.parse_error


def test_heuristic_diagnosis_contract(monkeypatch):
    monkeypatch.setattr(settings, "LLM_MOCK", True)
    result, model = run_diagnosis(
        "张三\n项目经历\n负责订单系统开发，使用 Redis 与 MySQL。\n技能\nJava、MySQL、Redis",
        "后端开发工程师",
    )
    assert model in {"heuristic-v1"}
    assert len(result.dimension_scores) == 5
    assert 0 <= result.overall_score <= 100
    assert result.summary
    assert isinstance(result.issues, list)


def valid_payload(quote: str = "负责订单系统开发") -> dict:
    return {
        "overall_score": 80,
        "summary": "结构清晰，量化不足。",
        "dimension_scores": [
            {"name": "项目深度", "score": 80},
            {"name": "技术广度", "score": 80},
            {"name": "表达结构", "score": 80},
            {"name": "成果量化", "score": 60},
            {"name": "岗位匹配", "score": 80},
        ],
        "issues": [
            {
                "type": "quantification",
                "severity": "high",
                "dimension": "成果量化",
                "quote": quote,
                "problem": "缺少结果指标。",
                "rewritten": "补充 P99 与 QPS。",
            }
        ],
    }


def test_missing_key_raises_503(monkeypatch):
    monkeypatch.setattr(settings, "LLM_MOCK", False)
    monkeypatch.setattr(settings, "LLM_API_KEY", "")

    with pytest.raises(DiagnosisError) as exc:
        run_diagnosis("负责订单系统开发。", None)

    assert exc.value.status_code == 503
    assert "LLM_API_KEY" in str(exc.value)


def test_invalid_json_retries_once_then_succeeds(monkeypatch):
    monkeypatch.setattr(settings, "LLM_MOCK", False)
    monkeypatch.setattr(settings, "LLM_API_KEY", "test-key")
    calls: list[int] = []

    def fake_chat(messages, *, max_tokens, **kwargs):
        calls.append(max_tokens)
        if len(calls) == 1:
            return LLMResponse(content="这不是 JSON", finish_reason="stop", model="fake-model")
        return LLMResponse(
            content=json.dumps(valid_payload(), ensure_ascii=False),
            finish_reason="stop",
            model="fake-model",
        )

    monkeypatch.setattr("app.services.diagnosis.chat", fake_chat)

    result, model = run_diagnosis("负责订单系统开发，使用 MySQL。" * 5, "后端开发")

    assert calls == [2000, 3000]
    # 短简历会被"材料上限"压分（<200 字 → 55），总分现在由维度加权 + 材料上限决定
    assert result.overall_score == 55
    assert model == "fake-model"


def test_invalid_json_twice_raises_502(monkeypatch):
    monkeypatch.setattr(settings, "LLM_MOCK", False)
    monkeypatch.setattr(settings, "LLM_API_KEY", "test-key")
    calls: list[int] = []

    def fake_chat(messages, *, max_tokens, **kwargs):
        calls.append(max_tokens)
        return LLMResponse(content="仍然不是 JSON", finish_reason="stop", model="fake-model")

    monkeypatch.setattr("app.services.diagnosis.chat", fake_chat)

    with pytest.raises(DiagnosisError) as exc:
        run_diagnosis("负责订单系统开发。" * 5, None)

    assert exc.value.status_code == 502
    assert len(calls) == 2


def test_quote_not_in_resume_is_removed():
    result = DiagnosisResult(
        overall_score=70,
        summary="测试总结文本",
        dimension_scores=[
            DimensionScore(name="项目深度", score=70),
            DimensionScore(name="技术广度", score=70),
            DimensionScore(name="表达结构", score=70),
            DimensionScore(name="成果量化", score=70),
            DimensionScore(name="岗位匹配", score=70),
        ],
        issues=[IssueOut(type="depth", severity="high", quote="简历里没有这句话", problem="x")],
    )

    sanitized = _sanitize_quotes(result, "真实简历内容：负责订单系统开发。")
    assert sanitized.issues[0].quote == ""


def test_extract_json_object_handles_fences():
    assert _extract_json_object('```json\n{"a": 1}\n```') == {"a": 1}


def test_recover_stale_pending(db_session, session_factory):
    user = User(username="stale_user", password_hash="x")
    db_session.add(user)
    db_session.commit()

    resume = Resume(
        user_id=user.id,
        filename="stale.pdf",
        file_path="missing.pdf",
        file_size=10,
        parse_status="pending",
        created_at=datetime.now() - timedelta(minutes=20),
    )
    db_session.add(resume)
    db_session.commit()

    assert recover_stale_pending(session_factory, older_than_minutes=10) == 1

    db_session.expire_all()
    refreshed = db_session.get(Resume, resume.id)
    assert refreshed.parse_status == "failed"
    assert "中断" in refreshed.parse_error


def test_reparse_failed_resume(client, db_session, monkeypatch, tmp_path):
    headers = register_and_login(client, "reparse_user")
    user = db_session.scalar(select(User).where(User.username == "reparse_user"))
    file_path = tmp_path / "failed.pdf"
    file_path.write_bytes(b"%PDF-1.4 failed")

    resume = Resume(
        user_id=user.id,
        filename="failed.pdf",
        file_path=str(file_path),
        file_size=file_path.stat().st_size,
        parse_status="failed",
        parse_error="旧错误",
    )
    db_session.add(resume)
    db_session.commit()
    resume_id = resume.id

    calls: list[int] = []
    monkeypatch.setattr("app.api.v1.resumes.parse_resume_task", lambda rid: calls.append(rid))

    response = client.post(f"/api/v1/resumes/{resume_id}/reparse", headers=headers)
    assert response.status_code == 200, response.text
    assert response.json()["parse_status"] == "pending"
    assert response.json()["parse_error"] is None
    assert calls == [resume_id]


def test_llm_client_requires_key(monkeypatch):
    monkeypatch.setattr(settings, "LLM_API_KEY", "")

    with pytest.raises(ClientError) as exc:
        get_client()

    assert exc.value.status_code == 503


def test_split_sections_handles_numbering_and_inline_content():
    text = normalize(
        "张三\n"
        "一、教育经历\n"
        "某大学 计算机 2022-2026\n"
        "二、项目经历：校园二手平台\n"
        "负责订单模块\n"
        "三、实习经历\n"
        "某公司 后端实习\n"
        "四、专业技能：Java、MySQL、Redis"
    )
    sections = split_sections(text)

    assert sections["education"] == ["某大学 计算机 2022-2026"]
    assert sections["projects"] == ["校园二手平台", "负责订单模块"]
    assert sections["experience"] == ["某公司 后端实习"]
    assert sections["skills"] == ["Java、MySQL、Redis"]
    assert sections["other"] == ["张三"]


def test_split_sections_handles_decorations_and_unknown_blocks():
    text = normalize(
        "张三\n"
        "【教育背景】\n"
        "某大学\n"
        "1. 项目经历\n"
        "校园平台\n"
        "（二）实习经历\n"
        "某公司\n"
        "• 技能\n"
        "Java、Redis\n"
        "自我评价：认真负责，抗压能力强\n"
        "获奖情况\n"
        "一等奖学金"
    )
    sections = split_sections(text)

    assert sections["education"] == ["某大学"]
    assert sections["projects"] == ["校园平台"]
    assert sections["experience"] == ["某公司"]
    assert sections["skills"] == ["Java、Redis"]
    assert sections["awards"] == ["一等奖学金"]
    # 未知板块必须切断上一节，不能污染 skills
    assert "认真负责，抗压能力强" in sections["other"]
    assert "认真负责，抗压能力强" not in sections["skills"]

    flattened = [line for lines in sections.values() for line in lines]
    for expected in ["某大学", "校园平台", "某公司", "Java、Redis", "一等奖学金"]:
        assert expected in flattened


def test_docx_blocks_keep_document_order(tmp_path):
    path = tmp_path / "ordered.docx"
    document = Document()
    document.add_paragraph("张三 - 后端开发")
    document.add_paragraph("教育经历")
    education = document.add_table(rows=1, cols=2)
    education.rows[0].cells[0].text = "某大学"
    education.rows[0].cells[1].text = "计算机 2022-2026"
    document.add_paragraph("项目经历")
    project = document.add_table(rows=1, cols=2)
    project.rows[0].cells[0].text = "校园二手平台"
    project.rows[0].cells[1].text = "负责订单模块，使用 MySQL 与 Redis"
    document.add_paragraph("专业技能")
    document.add_paragraph("Java、MySQL、Redis、Kafka、Docker、Spring Boot、Git")
    document.save(path)

    _, sections = parse_file(str(path))

    assert "某大学" in sections["education"][0]
    assert "校园二手平台" in sections["projects"][0]
    assert not any("校园二手平台" in line for line in sections["education"])
    assert any("Java" in line for line in sections["skills"])


def test_normalize_keeps_paragraph_breaks():
    assert normalize("a\n\n\nb") == "a\n\nb"


def test_split_sections_handles_qualified_headings():
    text = normalize(
        "张三\n"
        "互联网实习经历：某公司\n"
        "Backend Intern\n"
        "校园项目经历\n"
        "视频平台\n"
        "教育经历（本科）\n"
        "某大学\n"
        "个人评价：认真负责"
    )
    sections = split_sections(text)

    assert sections["experience"] == ["某公司", "Backend Intern"]
    assert sections["projects"] == ["视频平台"]
    assert sections["education"] == ["本科", "某大学"]
    assert "认真负责" in sections["other"]
