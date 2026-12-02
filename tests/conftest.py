import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.db.session import get_db
from app.main import app
from app.models import Base


@pytest.fixture(autouse=True)
def hermetic_observability(monkeypatch):
    """单测不碰 Redis / MySQL 观测表：关掉缓存、日志、限流与预算。

    这些能力在真实环境默认开启，但单测要可重复、可离线；
    需要验证它们本身时，用例内部再单独打开（见 test_observability.py）。
    """
    from app.core.config import settings

    monkeypatch.setattr(settings, "LLM_LOG_ENABLED", False)
    monkeypatch.setattr(settings, "LLM_CACHE_ENABLED", False)
    monkeypatch.setattr(settings, "RATE_LIMIT_ENABLED", False)
    monkeypatch.setattr(settings, "LLM_DAILY_BUDGET_YUAN", 0.0)


@pytest.fixture(autouse=True)
def interview_graph_in_memory(monkeypatch):
    """每个测试用独立的内存 checkpointer，避免图状态串场、也不落盘。"""
    from langgraph.checkpoint.memory import InMemorySaver

    from app.services import interview_graph

    graph = interview_graph.build_graph(InMemorySaver())
    monkeypatch.setattr(interview_graph, "get_graph", lambda: graph)


@pytest.fixture
def session_factory():
    """每个测试一个独立的内存库；StaticPool 保证同一连接可见。"""
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(bind=engine)
    return sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)


@pytest.fixture
def db_session(session_factory):
    db = session_factory()
    try:
        yield db
    finally:
        db.close()


@pytest.fixture
def client(session_factory):
    def override_get_db():
        db = session_factory()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_get_db
    # 不使用 with：跳过 lifespan，避免测试启动时触碰真实 MySQL 的恢复逻辑
    client = TestClient(app)
    try:
        yield client
    finally:
        app.dependency_overrides.clear()
