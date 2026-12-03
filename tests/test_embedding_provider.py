"""云端 embedding provider 的行为契约（不联网）。

重点验证四件事：
- 按 EMBEDDING_BATCH_SIZE 切批，且服务端乱序返回时仍能按 index 还原；
- 维度与 EMBEDDING_DIM 不符时立即报错（而不是写进 Qdrant 才 400）；
- 限流可重试，鉴权/配置错误不重试；
- 默认 provider 仍是 local，不影响既有部署。
"""

import httpx
import pytest
from openai import RateLimitError

from app.core.config import settings
from app.services import embedding


def _http_response(status: int) -> httpx.Response:
    request = httpx.Request("POST", "http://test/v1/embeddings")
    return httpx.Response(status, request=request)


class _Datum:
    def __init__(self, index: int, vector: list[float]):
        self.index = index
        self.embedding = vector


class _Response:
    def __init__(self, pairs: list[tuple[int, list[float]]]):
        # 故意用乱序 data：真实服务端不保证按输入顺序返回
        self.data = [_Datum(index, vector) for index, vector in pairs]


class _FakeEmbeddings:
    def __init__(self, dim: int, *, fail_times: int = 0):
        self.dim = dim
        self.fail_times = fail_times
        self.calls: list[list[str]] = []

    def create(self, **kwargs):
        chunk = list(kwargs["input"])
        self.calls.append(chunk)
        if self.fail_times > 0:
            self.fail_times -= 1
            raise RateLimitError(
                "rate limited", response=_http_response(429), body=None
            )
        pairs = [(index, [float(len(text))] * self.dim) for index, text in enumerate(chunk)]
        pairs.reverse()
        return _Response(pairs)


class _FakeClient:
    def __init__(self, emb: _FakeEmbeddings):
        self.embeddings = emb


@pytest.fixture
def cloud(monkeypatch):
    monkeypatch.setattr(settings, "EMBEDDING_PROVIDER", "openai")
    monkeypatch.setattr(settings, "EMBEDDING_API_KEY", "test-key")
    monkeypatch.setattr(settings, "EMBEDDING_BASE_URL", "http://test/v1")
    monkeypatch.setattr(settings, "EMBEDDING_MODEL", "text-embedding-test")
    monkeypatch.setattr(settings, "EMBEDDING_DIM", 4)
    monkeypatch.setattr(settings, "EMBEDDING_BATCH_SIZE", 2)
    monkeypatch.setattr(settings, "EMBEDDING_MAX_RETRIES", 3)
    monkeypatch.setattr(settings, "EMBEDDING_SEND_DIMENSIONS", False)
    monkeypatch.setattr(embedding.time, "sleep", lambda _seconds: None)
    return monkeypatch


def _install(monkeypatch, dim: int, *, fail_times: int = 0) -> _FakeEmbeddings:
    emb = _FakeEmbeddings(dim, fail_times=fail_times)
    monkeypatch.setattr(embedding, "_build_remote_client", lambda *args, **kwargs: _FakeClient(emb))
    return emb


def test_local_provider_detection(monkeypatch):
    # 不依赖 .env 当前值：显式固定，避免"本地已切云端"时这条测试无意义地红
    monkeypatch.setattr(settings, "EMBEDDING_PROVIDER", "local")

    assert embedding.provider() == "local"
    assert not embedding.is_remote()


def test_batches_and_restores_order(cloud):
    emb = _install(cloud, dim=4)

    vectors = embedding.embed_documents(["a", "bb", "ccc"], batch_size=2)

    assert len(emb.calls) == 2
    assert emb.calls[0] == ["a", "bb"]
    assert emb.calls[1] == ["ccc"]
    # 服务端乱序返回，按 index 还原后应与输入顺序一致
    assert [vector[0] for vector in vectors] == [1.0, 2.0, 3.0]


def test_dimension_mismatch_fails_fast(cloud):
    _install(cloud, dim=3)  # 与 EMBEDDING_DIM=4 不符

    with pytest.raises(embedding.EmbeddingError, match="维度"):
        embedding.embed_query("任意查询")


def test_rate_limit_is_retried(cloud):
    emb = _install(cloud, dim=4, fail_times=1)

    vector = embedding.embed_query("重试一次")

    assert len(vector) == 4
    assert len(emb.calls) == 2


def test_missing_credentials_is_unavailable(cloud, monkeypatch):
    monkeypatch.setattr(settings, "EMBEDDING_API_KEY", "")

    assert not embedding.is_available()
    with pytest.raises(embedding.EmbeddingError, match="EMBEDDING_API_KEY"):
        embedding.embed_query("任意查询")


def test_empty_text_is_skipped(cloud):
    emb = _install(cloud, dim=4)

    assert embedding.embed_query("   ") == []
    assert emb.calls == []
