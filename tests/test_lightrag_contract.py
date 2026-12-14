"""LightRAG 契約測試：本專案依賴的幾項內部行為，升級 LightRAG 後要在這裡先壞掉。

依賴的行為都不在 LightRAG 的公開 API 承諾內：
- 抽取時讀取 `lightrag.prompt.PROMPTS`（extraction_prompt.py 以覆寫該 dict 換掉提示詞）
- 抽取快取的格式，以及 `operate._process_extraction_result`（relation_direction.py 藉此還原關係方向）
- 重複送件會產生 `dup-*` 的 failed 紀錄（engine.purge_duplicate_markers 刪除它們）

用三篇虛構新聞與手寫的固定抽取結果跑完整的 LightRAG 流程；不連 LLM、Ollama 或網路。
"""
from functools import partial

import networkx as nx
import numpy as np
import pytest
from lightrag import LightRAG
from lightrag.base import DocStatus
from lightrag.kg.shared_storage import finalize_share_data
from lightrag.utils import EmbeddingFunc, Tokenizer

from src.config.settings import settings
from src.indexer import factory
from src.indexer.engine import GraphIndexer
from src.indexer.relation_direction import load_direction_index
from src.indexer.schema import relation_types_of
from src.ingestion.models import SemiconductorDocument

D = "<|#|>"
DONE = "<|COMPLETE|>"


def _entity(name, kind):
    return D.join(["entity", name, kind, f"{name}的描述"])


def _relation(source, target, keywords):
    return D.join(["relation", source, target, keywords, f"{source}與{target}的關係"])


# 新聞內文 -> LLM 應回傳的抽取結果
ARTICLES = {
    "台積電的先進製程依賴艾司摩爾供應的EUV微影設備。": [
        _entity("台積電", "company"),
        _entity("艾司摩爾", "company"),
        _entity("EUV微影設備", "product"),
        _relation("艾司摩爾", "台積電", "SUPPLIES_TO,微影設備"),
        _relation("艾司摩爾", "EUV微影設備", "PRODUCES,微影設備"),
    ],
    "聯發科的手機晶片委由台積電代工生產。": [
        _entity("聯發科", "company"),
        _entity("台積電", "company"),
        _relation("聯發科", "台積電", "DEPENDS_ON,代工產能"),
    ],
    "台積電持續擴充CoWoS先進封裝產能。": [
        _entity("台積電", "company"),
        _entity("CoWoS", "technology"),
        _relation("台積電", "CoWoS", "PRODUCES,先進封裝"),
    ],
}

# (來源, 目標, 關係類型)；LightRAG 依字串排序存邊，圖上看不出方向
DIRECTED = [
    ("艾司摩爾", "台積電", "SUPPLIES_TO"),
    ("艾司摩爾", "EUV微影設備", "PRODUCES"),
    ("聯發科", "台積電", "DEPENDS_ON"),
    ("台積電", "CoWoS", "PRODUCES"),
]


class _CharTokenizer:
    """一個字元一個 token；預設的 tiktoken 首次使用要上網下載編碼表。"""

    def encode(self, content):
        return [ord(c) for c in content]

    def decode(self, tokens):
        return "".join(chr(t) for t in tokens)


@pytest.fixture
async def indexed(request, monkeypatch, tmp_path):
    """把三篇新聞送進真正的 LightRAG，只有 LLM、嵌入與分詞器是假的。"""
    system_prompts = []
    ollama = {"up": True}

    async def fake_llm(prompt, system_prompt=None, history_messages=None, **kwargs):
        system_prompts.append(system_prompt)
        if history_messages:  # 第二輪補抽：沒有更多內容
            return DONE
        for text, lines in ARTICLES.items():
            if text in prompt:
                return "\n".join([*lines, DONE])
        return DONE

    async def fake_embed(texts, **kwargs):
        if not ollama["up"]:
            raise ConnectionError("Failed to connect to Ollama")
        return np.ones((len(texts), settings.llm.embedding.dim))

    embedding = EmbeddingFunc(embedding_dim=settings.llm.embedding.dim, max_token_size=8192, func=fake_embed)
    monkeypatch.setattr(factory, "_build_llm", lambda provider: (fake_llm, {}))
    monkeypatch.setattr(factory, "_build_embedding", lambda provider: embedding)
    monkeypatch.setattr(factory, "LightRAG", partial(LightRAG, tokenizer=Tokenizer("char", _CharTokenizer())))
    monkeypatch.setattr(GraphIndexer, "_instance", None)  # 不碰正式的單例

    indexer = GraphIndexer()
    indexer.work_dir = str(tmp_path)
    documents = [
        SemiconductorDocument(
            doc_id=str(i),
            source_url=f"https://example.com/{i}",
            source_type="news",
            published_at="2026-01-01T00:00:00Z",
            content=text,
        )
        for i, text in enumerate(ARTICLES)
    ]
    # 測試可用 parametrize(indirect=True) 讓嵌入服務在擷取時離線
    ollama["up"] = getattr(request, "param", True)
    indexer.ollama = ollama
    await indexer.ingest_documents(documents)
    yield indexer, documents, system_prompts, tmp_path

    await indexer.close()
    finalize_share_data()  # LightRAG 的共用狀態是行程層級的全域變數


async def _count(indexer, status):
    return len(await indexer.rag.doc_status.get_docs_by_status(status))


async def test_extraction_uses_the_project_prompt(indexed):
    indexer, _documents, system_prompts, _workspace = indexed

    assert await _count(indexer, DocStatus.PROCESSED) == len(ARTICLES)
    assert system_prompts
    for prompt in system_prompts:
        assert "半導體供應鏈的資深產業分析師" in prompt  # STRICT_SYSTEM_PROMPT
        assert "花蓮地震" in prompt  # STRICT_EXAMPLES
        assert "{tuple_delimiter}" not in prompt


async def test_graph_keeps_entities_and_relation_types(indexed):
    _indexer, _documents, _prompts, workspace = indexed
    graph = nx.read_graphml(workspace / "graph_chunk_entity_relation.graphml")

    for source, target, relation in DIRECTED:
        assert relation in relation_types_of(graph.edges[source, target]["keywords"])


async def test_direction_is_recovered_from_the_extract_cache(indexed):
    _indexer, _documents, _prompts, workspace = indexed
    graph = nx.read_graphml(workspace / "graph_chunk_entity_relation.graphml")

    index = await load_direction_index(str(workspace), graph.nodes)

    for source, target, relation in DIRECTED:
        assert index.direction(source, target, relation) == (source, target)
        assert index.direction(target, source, relation) == (source, target)


async def test_resubmitted_documents_leave_purgeable_dup_markers(indexed):
    indexer, documents, _prompts, _workspace = indexed

    await indexer.ingest_documents(documents)

    failed = await indexer.rag.doc_status.get_docs_by_status(DocStatus.FAILED)
    assert len(failed) == len(ARTICLES)
    assert all(doc_id.startswith("dup-") for doc_id in failed)
    assert await indexer.purge_duplicate_markers() == len(ARTICLES)
    assert await _count(indexer, DocStatus.FAILED) == 0
    assert await _count(indexer, DocStatus.PROCESSED) == len(ARTICLES)

@pytest.mark.parametrize("indexed", [False], indirect=True)
async def test_failed_documents_are_reported_and_retried(indexed):
    indexer, _documents, _prompts, _workspace = indexed

    # ainsert 沒有拋例外（fixture 走得到這裡），失敗只記在 doc_status
    errors = await indexer.unindexed_errors()
    assert len(errors) == len(ARTICLES)
    assert all("Ollama" in error for error in errors)

    indexer.ollama["up"] = True
    await indexer.resume_stuck_docs()

    assert await indexer.unindexed_errors() == []
