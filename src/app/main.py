import os
import threading
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy.orm.exc import StaleDataError

from app.api.router import api_router
from app.core.config import settings
from app.services.parser import recover_stale_pending


def _warm_embedding() -> None:
    """按 provider 预热：本地模型放守护线程加载，云端只校验配置。

    首次加载本地模型要十几秒；放在守护线程里既不阻塞启动，也不拖慢第一个请求。
    云端没有模型可预热，且不该让启动依赖外部网络，所以只打印配置是否就绪。
    """
    if not settings.ENABLE_VECTOR_SEARCH:
        return

    from app.services import embedding

    if not embedding.is_available():
        print(
            "向量检索已开启，但 embedding 配置不完整："
            "云端模式需要 EMBEDDING_API_KEY + EMBEDDING_BASE_URL；本地模式需要安装 fastembed。"
            "向量补位将按需降级。"
        )
        return

    if embedding.is_remote():
        print(f"向量补位使用云端 embedding（{embedding.describe()}）")
        return

    def run() -> None:
        try:
            embedding.get_model()
            print("embedding 模型已预热，向量补位可用")
        except Exception as exc:  # noqa: BLE001  预热失败只影响补位，不影响主链路
            print(f"embedding 预热失败（向量补位将按需加载）：{exc}")

    threading.Thread(target=run, name="embedding-warmup", daemon=True).start()


def _configure_tracing() -> None:
    """把 .env 里的 LangSmith 配置注入环境变量。

    LangSmith SDK 只读 `os.environ`，pydantic 从 .env 读到的值不会自动出现在
    进程环境里；少这一步的表现是"明明配了 key，LangSmith 上一条 trace 都没有"。
    必须在任何 LangGraph / langsmith 调用之前执行。
    """
    if not settings.LANGSMITH_TRACING:
        return
    if not (settings.LANGSMITH_API_KEY or "").strip():
        print("LANGSMITH_TRACING=true 但缺少 LANGSMITH_API_KEY，tracing 不会生效")
        return
    os.environ.setdefault("LANGSMITH_TRACING", "true")
    os.environ.setdefault("LANGSMITH_API_KEY", settings.LANGSMITH_API_KEY)
    os.environ.setdefault("LANGSMITH_PROJECT", settings.LANGSMITH_PROJECT)
    if settings.LANGSMITH_ENDPOINT:
        os.environ.setdefault("LANGSMITH_ENDPOINT", settings.LANGSMITH_ENDPOINT)
    print(
        f"LangSmith tracing 已开启（project={settings.LANGSMITH_PROJECT}）；"
        "简历与回答全文会上报，仅建议本地调试时使用"
    )


@asynccontextmanager
async def lifespan(app: FastAPI):
    print("应用启动中...")
    _configure_tracing()
    stale = recover_stale_pending()
    if stale:
        print(f"已将 {stale} 条超时未解析的简历标记为 failed，可在页面重新解析")
    _warm_embedding()
    yield
    print("应用关闭中...")


def create_app() -> FastAPI:
    app = FastAPI(
        title=settings.PROJECT_NAME,
        description="JD Agent API",
        version=settings.VERSION,
        lifespan=lifespan,
    )

    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.BACKEND_CORS_ORIGINS,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.get("/health", tags=["health"])
    def health():
        return {
            "status": "ok",
            "llm_configured": bool((settings.LLM_API_KEY or "").strip()),
            "llm_model": settings.LLM_MODEL,
            "llm_mock": settings.LLM_MOCK,
        }

    @app.exception_handler(StaleDataError)
    async def stale_session_handler(request, exc: StaleDataError):
        """乐观锁冲突：客户端拿着旧版本提交，应刷新后重试而不是覆盖别人的写入。"""
        return JSONResponse(
            status_code=409,
            content={"detail": "会话已被其他请求修改，请刷新页面后重试"},
        )

    app.include_router(api_router, prefix="/api/v1")
    return app


app = create_app()
