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

    # 按场景的超时。全局 60s 对"短输出"场景太宽：实测 growth_suggest 单次成功
    # 平均 21s、最慢 98.7s（叠加内部重试），把成长页拖到不可用。
    # 短输出的调用应当更快失败、走降级，而不是让用户干等。
    LLM_TIMEOUT_SHORT_SECONDS: int = 20    # 补法、改写、选题这类 ≤400 token 的输出
    LLM_TIMEOUT_JUDGE_SECONDS: int = 45    # 判卷：输出稍长，但仍不该等到 60s
    LLM_TIMEOUT_DIRECTOR_SECONDS: int = 45  # 面试官决策
    LLM_TIMEOUT_LONG_SECONDS: int = 90     # 诊断报告、claim 批量抽取这类长 JSON 输出

    # 调用观测：每次模型调用落一条 llm_call_log，按 token 估算成本
    LLM_LOG_ENABLED: bool = True
    # 单价（元 / 1K token），按所用模型填；报表与熔断都用这个口径
    LLM_PRICE_INPUT_PER_1K: float = 0.0005
    LLM_PRICE_OUTPUT_PER_1K: float = 0.002
    # 精确缓存：全量 prompt 哈希为 key，命中即不调用模型
    LLM_CACHE_ENABLED: bool = True
    LLM_CACHE_TTL_SECONDS: int = 3600
    # 单用户当日成本熔断；0 表示不限制
    LLM_DAILY_BUDGET_YUAN: float = 5.0

    # 限流：用户 + 分钟窗口；Redis 不可用时放行，不让限流变成单点
    RATE_LIMIT_ENABLED: bool = True
    RATE_LIMIT_LLM_PER_MINUTE: int = 30
    RATE_LIMIT_GENERAL_PER_MINUTE: int = 120

    # 幂等键保留时长（小时）
    IDEMPOTENCY_TTL_HOURS: int = 24

    # LangGraph 执行位置（checkpoint）存 Redis；业务事实仍只在 MySQL
    REDIS_URL: str = "redis://localhost:6380/0"
    CHECKPOINT_TTL_MINUTES: int = 60 * 24 * 7
    DIAGNOSIS_PROMPT_VERSION: str = "diagnosis-v1"

    # 向量检索：Qdrant 只是派生索引，MySQL 仍是唯一事实源
    QDRANT_URL: str = "http://127.0.0.1:6334"
    QDRANT_COLLECTION: str = "interview_questions"
    QDRANT_KB_COLLECTION: str = "kb_chunks"
    # embedding 提供方：local = fastembed 本地 ONNX（默认，无外部依赖）；
    # openai = 任意 OpenAI 兼容的云端 /v1/embeddings
    EMBEDDING_PROVIDER: str = "local"
    EMBEDDING_MODEL: str = "jinaai/jina-embeddings-v2-base-zh"
    EMBEDDING_DIM: int = 768
    # 密钥只放 .env（已 gitignore），不要写进代码默认值
    EMBEDDING_API_KEY: str = ""
    EMBEDDING_BASE_URL: str = ""
    EMBEDDING_BATCH_SIZE: int = 10
    EMBEDDING_TIMEOUT_SECONDS: int = 30
    EMBEDDING_MAX_RETRIES: int = 3
    # 只有 text-embedding-3-* 这类支持 dimensions 参数的模型才可开；
    # 开启后必须和 EMBEDDING_DIM 一致，否则 Qdrant 会拒绝写入
    EMBEDDING_SEND_DIMENSIONS: bool = False

    # LangSmith 追踪（可选，默认关闭）。只用于本地调试 LangGraph 节点耗时与
    # LLM 调用明细；**开启后简历全文、面试回答会离开本机**，不要在生产默认打开。
    LANGSMITH_TRACING: bool = False
    LANGSMITH_API_KEY: str = ""
    LANGSMITH_PROJECT: str = "jdagent"
    LANGSMITH_ENDPOINT: str = ""  # 自建实例或代理时再填
    # 默认关闭：393 道术语题库上实测混合检索会稀释 BM25F（0.886 → 0.791）。
    # 开启后只用于"BM25 无结果时补位"，不参与常规排序（详见 ADR-009）。
    ENABLE_VECTOR_SEARCH: bool = False
    # 向量补位的最低余弦相似度。**这个值与 embedding 模型强绑定，换模型必须重标**：
    # jina-v2-base-zh（本地）：相关 0.40-0.54 / 无关 0.11-0.12 → 0.3 合适；
    # bge-m3（硅基流动）  ：相关 0.79-0.83 / 无关 0.34-0.50 → 0.3 形同虚设，约需 0.6。
    # 默认值按本地模型给；切云端请在 .env 里覆盖，并用金标集扫描确认召回不掉。
    VECTOR_MIN_SCORE: float = 0.3


settings = Settings()
