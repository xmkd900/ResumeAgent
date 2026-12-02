import json

from fastapi import APIRouter, Depends, Header, HTTPException, Query
from fastapi.responses import StreamingResponse
from sqlalchemy.orm import Session

from app.core.dependencies import get_current_user
from app.core.rate_limit import general_rate_limit, llm_rate_limit
from app.db.session import get_db
from app.models import User
from app.observability.context import llm_scope
from app.schemas.interview import (
    AnswerRequest,
    AnswerResponse,
    InterviewCreateRequest,
    InterviewListOut,
    InterviewSessionDetailOut,
    InterviewSessionOut,
)
from app.services.idempotency import (
    IdempotencyError,
    abandon,
    begin,
    fingerprint,
    succeed,
)
from app.services.interview import (
    InterviewError,
    abort_interview,
    create_interview,
    finish_interview,
    get_interview_detail,
    list_interviews,
    pause_interview,
    prepare_answer,
    prepare_next_question,
    resume_interview,
    stream_answer,
    stream_next_question,
    submit_answer,
)
from app.services.interview_director import DirectorError
from app.services.interview_judge import JudgeError

router = APIRouter(
    prefix="/interviews",
    tags=["interviews"],
    dependencies=[Depends(general_rate_limit)],
)

SSE_HEADERS = {
    "Cache-Control": "no-cache",
    "Connection": "keep-alive",
    "X-Accel-Buffering": "no",
}


def _http_error(exc: Exception) -> HTTPException:
    status = getattr(exc, "status_code", 409)
    return HTTPException(status_code=status, detail=str(exc))


def _sse(event: str, data: dict) -> str:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


def _replay_stream(payload: dict) -> StreamingResponse:
    """重复的流式提交：不重新跑图，直接回放首次的 result 事件。"""

    def stream():
        yield _sse("result", payload)

    return StreamingResponse(
        stream(),
        media_type="text/event-stream",
        headers={**SSE_HEADERS, "X-Idempotent-Replay": "true"},
    )



@router.post(
    "", response_model=InterviewSessionDetailOut, status_code=201, dependencies=[Depends(llm_rate_limit)]
)
def create(
    payload: InterviewCreateRequest,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    try:
        with llm_scope(user_id=user.id):
            return create_interview(
                db,
                user_id=user.id,
                position=payload.position,
                resume_id=payload.resume_id,
                jd_text=payload.jd_text,
                max_questions=payload.max_questions,
            )
    except (InterviewError, DirectorError) as exc:
        raise _http_error(exc) from exc


@router.get("", response_model=InterviewListOut)
def list_sessions(
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=50),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    rows, total = list_interviews(db, user_id=user.id, page=page, page_size=page_size)
    return InterviewListOut(
        items=[InterviewSessionOut.model_validate(row) for row in rows],
        total=total,
    )


@router.get("/{session_id}", response_model=InterviewSessionDetailOut)
def detail(
    session_id: int,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    try:
        return get_interview_detail(db, user_id=user.id, session_id=session_id)
    except InterviewError as exc:
        raise _http_error(exc) from exc


@router.post(
    "/{session_id}/answer",
    response_model=AnswerResponse,
    dependencies=[Depends(llm_rate_limit)],
)
def answer(
    session_id: int,
    payload: AnswerRequest,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """提交回答（非流式）。带 `Idempotency-Key` 时重复提交直接回放首次结果。"""
    try:
        claim = begin(
            db,
            user_id=user.id,
            key=idempotency_key,
            endpoint="answer",
            request_hash=fingerprint(session_id, payload.answer),
        )
    except IdempotencyError as exc:
        raise _http_error(exc) from exc

    if claim is not None and claim.replay is not None:
        return AnswerResponse.model_validate(claim.replay)

    try:
        with llm_scope(user_id=user.id, session_id=session_id):
            response = submit_answer(
                db,
                user_id=user.id,
                session_id=session_id,
                answer=payload.answer,
            )
    except (InterviewError, JudgeError, DirectorError) as exc:
        abandon(db, claim)
        raise _http_error(exc) from exc
    except Exception:
        abandon(db, claim)
        raise

    succeed(db, claim, response.model_dump(mode="json"))
    return response


@router.post("/{session_id}/answer/stream", dependencies=[Depends(llm_rate_limit)])
def answer_stream(
    session_id: int,
    payload: AnswerRequest,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """SSE：逐节点推送"正在判卷/检索/整理问题"，最后给出结果。

    校验失败仍返回普通 HTTP 错误（还没开始流）；流中途失败用 event: error。
    带 `Idempotency-Key` 时：并发重复提交返回 409，已完成的返回回放流。
    """
    try:
        claim = begin(
            db,
            user_id=user.id,
            key=idempotency_key,
            endpoint="answer_stream",
            request_hash=fingerprint(session_id, payload.answer),
        )
    except IdempotencyError as exc:
        raise _http_error(exc) from exc

    if claim is not None and claim.replay is not None:
        return _replay_stream(claim.replay)

    try:
        session = prepare_answer(db, user_id=user.id, session_id=session_id)
    except InterviewError as exc:
        abandon(db, claim)
        raise _http_error(exc) from exc
    except Exception:
        abandon(db, claim)
        raise

    def event_stream():
        result_payload: dict | None = None
        try:
            for item in stream_answer(db, session, payload.answer):
                if item["event"] == "result":
                    result_payload = item["data"]
                yield _sse(item["event"], item["data"])
        finally:
            # 只有真的产出 result 才算成功；中途失败/客户端断连都要释放占位
            if result_payload is not None:
                succeed(db, claim, result_payload)
            else:
                abandon(db, claim)

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers=SSE_HEADERS,
    )


@router.post("/{session_id}/next-question/stream")
def next_question_stream(
    session_id: int,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """只补出下一题：上一次判卷成功、但出题失败时使用，不重复判卷。"""
    try:
        session = prepare_next_question(db, user_id=user.id, session_id=session_id)
    except InterviewError as exc:
        raise _http_error(exc) from exc

    def event_stream():
        for item in stream_next_question(db, session):
            yield _sse(item["event"], item["data"])

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers=SSE_HEADERS,
    )


@router.post("/{session_id}/pause", response_model=InterviewSessionDetailOut)
def pause(
    session_id: int,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    try:
        return pause_interview(db, user_id=user.id, session_id=session_id)
    except InterviewError as exc:
        raise _http_error(exc) from exc


@router.post("/{session_id}/resume", response_model=InterviewSessionDetailOut)
def resume(
    session_id: int,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    try:
        return resume_interview(db, user_id=user.id, session_id=session_id)
    except InterviewError as exc:
        raise _http_error(exc) from exc


@router.post(
    "/{session_id}/finish",
    response_model=InterviewSessionDetailOut,
    dependencies=[Depends(llm_rate_limit)],
)
def finish(
    session_id: int,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    try:
        with llm_scope(user_id=user.id, session_id=session_id):
            return finish_interview(db, user_id=user.id, session_id=session_id)
    except (InterviewError, JudgeError, DirectorError) as exc:
        raise _http_error(exc) from exc


@router.post("/{session_id}/abort", response_model=InterviewSessionDetailOut)
def abort(
    session_id: int,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    try:
        return abort_interview(db, user_id=user.id, session_id=session_id)
    except InterviewError as exc:
        raise _http_error(exc) from exc
