"""/health：狀態判定與狀態碼。嵌入服務以假的 ollama client 取代，不連線。"""
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

import src.api.health as health_api
from src.api.main import app
from src.query.doc_repository import get_document_repository
from src.services.search_service import get_indexer
from tests.test_search_service import FakeDocRepo


@pytest.fixture
def client():
    yield TestClient(app)
    app.dependency_overrides.clear()


def setup(monkeypatch, ready=True, repo=None, embedder="ok"):
    app.dependency_overrides[get_indexer] = lambda: SimpleNamespace(is_ready=ready)
    app.dependency_overrides[get_document_repository] = lambda: repo or FakeDocRepo()

    async def fake_check():
        return embedder

    monkeypatch.setattr(health_api, "check_embedder", fake_check)


def test_ok(client, monkeypatch):
    setup(monkeypatch)
    res = client.get("/health")
    assert res.status_code == 200
    assert res.json()["status"] == "ok"
    assert res.json()["checks"]["corpus"]["documents"] > 0


@pytest.mark.parametrize(
    "kwargs",
    [{"embedder": "unreachable"}, {"embedder": "model_missing"}, {"repo": FakeDocRepo(urls=())}],
    ids=["embedder-down", "model-missing", "empty-corpus"],
)
def test_degraded_stays_200(client, monkeypatch, kwargs):
    setup(monkeypatch, **kwargs)
    res = client.get("/health")
    assert res.status_code == 200
    assert res.json()["status"] == "degraded"


def test_uninitialized_index_is_503(client, monkeypatch):
    setup(monkeypatch, ready=False)
    res = client.get("/health")
    assert res.status_code == 503
    assert res.json()["status"] == "unavailable"


@pytest.mark.parametrize(
    "installed, expected",
    [(["bge-m3:latest"], "ok"), (["other:latest"], "model_missing"), (None, "unreachable")],
)
async def test_check_embedder(monkeypatch, installed, expected):
    embedding = SimpleNamespace(provider="ollama", model="bge-m3", host="http://embedder.test")
    monkeypatch.setattr(health_api, "settings", SimpleNamespace(llm=SimpleNamespace(embedding=embedding, host=None)))

    class FakeClient:
        def __init__(self, **kwargs):
            pass

        async def list(self):
            if installed is None:
                raise ConnectionError("refused")
            return SimpleNamespace(models=[SimpleNamespace(model=name) for name in installed])

    monkeypatch.setattr(health_api.ollama, "AsyncClient", FakeClient)

    assert await health_api.check_embedder() == expected
