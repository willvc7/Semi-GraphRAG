"""路由層：權杖、請求驗證、錯誤碼。

TestClient 不用 with 區塊，因此不會跑 lifespan（不初始化 LightRAG）；需要 LightRAG 的依賴換成假物件。
只打會在驗證階段結束、或由假物件處理的請求，不寫入 data/。
"""
import csv
import re
import tomllib
from pathlib import Path

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

import src.api.entities as entities_api
import src.api.security as security
import src.api.upload as upload_api
from src.api.main import API_VERSION, OPENAPI_TAGS, app, docs_urls
from src.services.search_service import SearchService, get_search_service
from tests.test_search_service import URL_A, FakeDocRepo, FakeIndexer, answer


@pytest.fixture
def client():
    yield TestClient(app)
    app.dependency_overrides.clear()


@pytest.fixture
def dev_mode(monkeypatch):
    """未設權杖 + development：管理端點放行。"""
    monkeypatch.setattr(security, "ADMIN_API_TOKEN", None)
    monkeypatch.setattr(security, "ENVIRONMENT", "development")


def use_search(indexer, repo=None):
    app.dependency_overrides[get_search_service] = lambda: SearchService(repo or FakeDocRepo(), indexer)


# --- /search ---

def test_search_returns_verified_answer(client):
    use_search(FakeIndexer(answer("台積電擴產 [1]。", {1: URL_A})))
    res = client.post("/api/v1/search", json={"query": "台積電"})
    assert res.status_code == 200
    assert res.json()["used_sources"][0]["url"] == URL_A


@pytest.mark.parametrize(
    "body",
    [{"query": ""}, {"query": "台積電", "mode": "bypass"}, {"query": "台積電", "temperature": 2}, {}],
    ids=["empty-query", "bypass-mode", "temperature-out-of-range", "missing-query"],
)
def test_search_rejects_invalid_requests(client, body):
    use_search(FakeIndexer())
    assert client.post("/api/v1/search", json=body).status_code == 422


def test_search_without_corpus_is_503(client):
    use_search(FakeIndexer(), FakeDocRepo(urls=()))
    assert client.post("/api/v1/search", json={"query": "台積電"}).status_code == 503


# --- 管理權杖 ---

def test_admin_endpoint_without_configured_token_is_403_outside_development(client, monkeypatch):
    monkeypatch.setattr(security, "ADMIN_API_TOKEN", None)
    monkeypatch.setattr(security, "ENVIRONMENT", "production")
    assert client.delete("/api/v1/entities/台積電").status_code == 403


@pytest.mark.parametrize(
    "headers",
    [{}, {"X-Admin-Token": "wrong"}, {"X-Admin-Token": "密碼".encode("utf-8")}],
    ids=["missing", "wrong", "non-ascii"],
)
def test_admin_endpoint_with_bad_token_is_401(client, monkeypatch, headers):
    # 非 ASCII 標頭曾讓 compare_digest 丟 TypeError → 500
    monkeypatch.setattr(security, "ADMIN_API_TOKEN", "s3cret")
    assert client.delete("/api/v1/entities/台積電", headers=headers).status_code == 401


async def test_non_ascii_admin_token_matches_utf8_header(monkeypatch):
    monkeypatch.setattr(security, "ADMIN_API_TOKEN", "密碼")
    # Starlette 以 latin-1 解碼 UTF-8 送來的標頭
    await security.require_admin("密碼".encode("utf-8").decode("latin-1"))
    with pytest.raises(HTTPException) as exc:
        await security.require_admin("密碼x".encode("utf-8").decode("latin-1"))
    assert exc.value.status_code == 401


# --- /entities/edit、/entities/merge ---

class FakeGraph:
    def __init__(self, nodes):
        self.nodes = nodes

    async def get_node(self, name):
        return self.nodes.get(name)

    async def get_all_nodes(self):
        return [{"id": name, **data} for name, data in self.nodes.items()]


class FakeRag:
    def __init__(self, nodes):
        self.chunk_entity_relation_graph = FakeGraph(nodes)
        self.edits = []
        self.merges = []

    async def aedit_entity(self, **kwargs):
        self.edits.append(kwargs)
        return {"entity_name": kwargs["entity_name"]}

    async def amerge_entities(self, **kwargs):
        self.merges.append(kwargs)
        return {"entity_name": kwargs["target_entity"]}


@pytest.fixture
def fake_rag(monkeypatch, dev_mode):
    rag = FakeRag({
        "台積電": {"entity_type": "company"},
        "某節點": {"entity_type": "UNKNOWN"},
        "無類型": {},
    })

    async def get_rag():
        return rag

    monkeypatch.setattr(entities_api, "_get_rag", get_rag)
    return rag


def edit(client, name, **updated):
    return client.post("/api/v1/entities/edit", json={"entity_name": name, "updated_data": updated, "allow_rename": False})


def test_entity_list_includes_aliases(client, fake_rag):
    entities = {e["name"]: e for e in client.get("/api/v1/entities").json()["data"]}
    assert "TSMC" in entities["台積電"]["aliases"]
    assert entities["某節點"]["aliases"] == []


def test_edit_rejects_out_of_schema_type(client, fake_rag):
    res = edit(client, "台積電", entity_type="Person", description="x")
    assert res.status_code == 422
    assert fake_rag.edits == []


def test_edit_rejects_unknown_fields(client, fake_rag):
    assert edit(client, "台積電", source_id="chunk-1").status_code == 422
    assert fake_rag.edits == []


def test_edit_rejects_oversized_description(client, fake_rag):
    assert edit(client, "台積電", description="字" * (entities_api.DESCRIPTION_MAX + 1)).status_code == 422


def test_edit_normalizes_schema_type_case(client, fake_rag):
    assert edit(client, "台積電", entity_type="Company", description="晶圓代工").status_code == 200
    assert fake_rag.edits[0]["updated_data"] == {"entity_type": "company", "description": "晶圓代工"}


@pytest.mark.parametrize("name, current_type", [("某節點", "UNKNOWN"), ("無類型", "Unknown")])
def test_edit_keeps_existing_legacy_type(client, fake_rag, name, current_type):
    """LightRAG 自動建立的 UNKNOWN 節點只改描述時，前端會原樣送回原類型，不能被拒。"""
    assert edit(client, name, entity_type=current_type, description="補充說明").status_code == 200


def test_edit_cannot_switch_to_another_legacy_type(client, fake_rag):
    assert edit(client, "某節點", entity_type="organization").status_code == 422


def test_edit_with_nothing_to_update_is_422(client, fake_rag):
    assert edit(client, "台積電").status_code == 422


def test_merge_validates_target_entity_data(client, fake_rag):
    res = client.post("/api/v1/entities/merge", json={
        "source_entities": ["TSMC"], "target_entity": "台積電", "target_entity_data": {"entity_type": "Person"},
    })
    assert res.status_code == 422
    assert fake_rag.merges == []


# --- /graph/export、/ingest ---

def test_graph_export_rejects_unknown_mode(client):
    assert client.get("/api/v1/graph/export", params={"mode": "bogus"}).status_code == 422


def test_unknown_job_is_404(client):
    assert client.get("/api/v1/ingest/jobs/does-not-exist").status_code == 404


@pytest.mark.parametrize(
    "filename, content, detail",
    [
        ("news.txt", b"a,b\n", ".csv"),
        ("news.csv", b"", "空"),
        ("news.csv", b"x" * (5 * 1024 * 1024 + 1), "5 MB"),
    ],
    ids=["not-csv", "empty", "too-large"],
)
def test_upload_rejects_bad_files(client, dev_mode, filename, content, detail):
    res = client.post("/api/v1/ingest/upload", files={"file": (filename, content, "text/csv")})
    assert res.status_code == 400
    assert detail in res.json()["detail"]

def test_upload_keeps_cells_starting_with_formula_chars(tmp_path, monkeypatch):
    # 存下的檔案只給 csv_scraper 讀：不可加 ' 前綴，否則會混進送給 LLM 的標題與摘要
    monkeypatch.setattr(upload_api, "UPLOAD_DIR", str(tmp_path))
    raw = "title,summary,link,published_at\n-5% 營收,+3 成長,https://example.com/a,2026-01-01\n".encode("utf-8")
    path = upload_api._validate_and_save_csv("news.csv", raw)
    with open(path, encoding="utf-8-sig", newline="") as f:
        row = next(csv.DictReader(f))
    assert (row["title"], row["summary"]) == ("-5% 營收", "+3 成長")


@pytest.mark.parametrize("env, api_host, expected", [
    ("development", None, "127.0.0.1"),
    ("development", "0.0.0.0", "0.0.0.0"),
    ("development", "", "127.0.0.1"),
    ("production", None, "0.0.0.0"),
])
def test_development_only_listens_locally_by_default(monkeypatch, env, api_host, expected):
    monkeypatch.setattr(security, "ENVIRONMENT", env)
    monkeypatch.delenv("API_HOST", raising=False)
    if api_host is not None:
        monkeypatch.setenv("API_HOST", api_host)
    assert security.bind_host() == expected


def _operations():
    for path, methods in app.openapi()["paths"].items():
        for method, operation in methods.items():
            yield method.upper(), path, operation


def test_every_endpoint_is_documented_in_swagger():
    tags = {t["name"] for t in OPENAPI_TAGS}
    for method, path, operation in _operations():
        assert set(operation.get("tags", [])) <= tags and operation.get("tags"), (method, path)
        assert operation.get("description"), (method, path)
        # 沒寫 summary 時 FastAPI 會用函式名產生英文標題
        assert re.search(r"[\u4e00-\u9fff]", operation["summary"]), (method, path)


def test_api_doc_lists_exactly_the_real_endpoints():
    text = Path("docs/api.md").read_text(encoding="utf-8")
    documented = {(m, p, bool(token.strip()))
                  for m, p, token in re.findall(r"^\| `(\w+)` \| `([^`]+)` \|([^|]*)\|", text, re.M)}
    # 401 只出現在掛了 require_admin 的端點（ADMIN_RESPONSES）
    actual = {(m, p, "401" in op["responses"]) for m, p, op in _operations()}
    assert documented == actual


def test_api_version_matches_project():
    project = tomllib.loads(Path("pyproject.toml").read_text(encoding="utf-8"))["project"]
    assert API_VERSION == project["version"]


def test_docs_and_spec_are_only_served_in_development():
    assert docs_urls("development")["openapi_url"] == "/openapi.json"
    assert not any(docs_urls("production").values())


def test_upload_rejects_unparsable_csv(client, dev_mode, tmp_path, monkeypatch):
    # csv 模組單一欄位上限 131072 字元；未關閉的引號會把後面整份檔案吃成一欄
    monkeypatch.setattr(upload_api, "UPLOAD_DIR", str(tmp_path))
    raw = b"title,summary,link,published_at\n\"" + b"x" * 140_000
    res = client.post("/api/v1/ingest/upload", files={"file": ("news.csv", raw, "text/csv")})
    assert res.status_code == 400
    assert "無法解析" in res.json()["detail"]
    assert list(tmp_path.iterdir()) == []


def test_upload_accepts_cr_only_line_endings(tmp_path, monkeypatch):
    monkeypatch.setattr(upload_api, "UPLOAD_DIR", str(tmp_path))
    raw = b"title,summary,link,published_at\rT,S,https://example.com/a,2026-01-01\r"
    path = upload_api._validate_and_save_csv("news.csv", raw)
    with open(path, encoding="utf-8-sig", newline="") as f:
        assert [r["title"] for r in csv.DictReader(f)] == ["T"]
