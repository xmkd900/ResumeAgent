import threading
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api.router import api_router
from app.core.config import settings
from app.services.parser import recover_stale_pending


def _warm_embedding() -> None:
    """后台预热 embedding 模型。

    首次加载要十几秒；放在守护线程里，既不阻塞启动，也不会拖慢第一个请求。
    只有开启向量检索时才预热——默认关闭时不该占这几百 MB 内存。
    """
    if not settings.ENABLE_VECTOR_SEARCH:
        return

    def run() -> None:
        try:
            from app.services import embedding

            embedding.get_model()
            print("embedding 模型已预热，向量补位可用")
        except Exception as exc:  # noqa: BLE001  预热失败只影响补位，不影响主链路
            print(f"embedding 预热失败（向量补位将按需加载）：{exc}")

    threading.Thread(target=run, name="embedding-warmup", daemon=True).start()


@asynccontextmanager
async def lifespan(app: FastAPI):
    print("应用启动中...")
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

    app.include_router(api_router, prefix="/api/v1")
    return app


app = create_app()
