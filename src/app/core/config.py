from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

# 无论从仓库根目录还是 src/ 启动，都读取同一份根目录 .env
BASE_DIR = Path(__file__).resolve().parents[3]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=BASE_DIR / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # 应用
    PROJECT_NAME: str = "JDAgent"
    VERSION: str = "0.1.0"
    BACKEND_CORS_ORIGINS: list[str] = [
        "http://localhost:5173",
        "http://127.0.0.1:5173",
    ]

    DATABASE_URL: str = "mysql+pymysql://root:123456@localhost:3307/jdagent?charset=utf8mb4"

    # JWT
    SECRET_KEY: str = "dev-secret-change-me"  # 生产环境必须换随机长密钥
    ALGORITHM: str = "HS256"
    ACCESS_TOKEN_EXPIRE_MINUTES: int = 60 * 24 * 7  # 7 天
    UPLOAD_DIR: str = str(BASE_DIR / "src" / "uploads")
    MAX_UPLOAD_MB: int = 10

    LLM_API_KEY: str = ""
    LLM_BASE_URL: str = "https://api.deepseek.com"
    LLM_MODEL: str = "deepseek-chat"
    LLM_MOCK: bool = False  # 无 key 时自动使用启发式诊断
    LLM_TIMEOUT_SECONDS: int = 60
    # LangGraph 执行位置（checkpoint）存 Redis；业务事实仍只在 MySQL
    REDIS_URL: str = "redis://localhost:6380/0"
    CHECKPOINT_TTL_MINUTES: int = 60 * 24 * 7
    DIAGNOSIS_PROMPT_VERSION: str = "diagnosis-v1"

    # 向量检索：Qdrant 只是派生索引，MySQL 仍是唯一事实源
    QDRANT_URL: str = "http://127.0.0.1:6334"
    QDRANT_COLLECTION: str = "interview_questions"
    QDRANT_KB_COLLECTION: str = "kb_chunks"
    EMBEDDING_MODEL: str = "jinaai/jina-embeddings-v2-base-zh"
    EMBEDDING_DIM: int = 768
    # 默认关闭：393 道术语题库上实测混合检索会稀释 BM25F（0.886 → 0.791）。
    # 开启后只用于"BM25 无结果时补位"，不参与常规排序（详见 ADR-009）。
    ENABLE_VECTOR_SEARCH: bool = False
    # 向量补位的最低余弦相似度。用 jina-v2-base-zh 实测：相关查询 top1 约
    # 0.40-0.54，无关查询 top1 仅 0.11-0.12，所以 0.3 能干净分开两堆。
    # （bge-small-zh 的无关查询 top1 有 0.22-0.47，0.5 阈值挡不住"区块链"这类）
    VECTOR_MIN_SCORE: float = 0.3


settings = Settings()
