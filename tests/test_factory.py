"""factory.create_lightrag_instance：設定值要真的傳進 LightRAG，嵌入模型紀錄要擋住來源不明的向量。

不連 LLM 或 Ollama：_build_llm / _build_embedding 換成假函式，只建立實例、不初始化儲存。
"""
import json

import numpy as np
import pytest
from lightrag.utils import EmbeddingFunc

from src.config.settings import settings
from src.indexer import factory


async def _fake_llm(prompt, **kwargs):
    return ""


async def _fake_embed(texts, **kwargs):
    return np.zeros((len(texts), settings.llm.embedding.dim))


@pytest.fixture
def offline_factory(monkeypatch):
    monkeypatch.setattr(factory, "_build_llm", lambda provider: (_fake_llm, {}))
    monkeypatch.setattr(
        factory,
        "_build_embedding",
        lambda provider: EmbeddingFunc(embedding_dim=settings.llm.embedding.dim, max_token_size=8192, func=_fake_embed),
    )


def test_settings_reach_lightrag_instance(offline_factory, tmp_path, monkeypatch):
    """LightRAG 的 dataclass 預設值在 import 時就讀定，settings 寫環境變數來不及生效（舊版實測停在 180 秒 / 0.2）。

    用與預設值不同的數字驗證確實是從 settings 傳進去的。
    """
    monkeypatch.setattr(settings.llm, "timeout_seconds", 777)
    rag_cfg = settings.llm.rag
    monkeypatch.setattr(rag_cfg, "cosine_threshold", 0.37)
    monkeypatch.setattr(rag_cfg, "top_k", 13)
    monkeypatch.setattr(rag_cfg, "chunk_top_k", 7)
    monkeypatch.setattr(rag_cfg, "max_entity_tokens", 1111)
    monkeypatch.setattr(rag_cfg, "max_relation_tokens", 2222)
    monkeypatch.setattr(rag_cfg, "max_total_tokens", 3333)

    rag = factory.create_lightrag_instance(str(tmp_path))

    assert rag.default_llm_timeout == 777
    assert rag.cosine_better_than_threshold == 0.37
    # 向量庫實際使用的門檻來自 vector_db_storage_cls_kwargs
    assert rag.vector_db_storage_cls_kwargs["cosine_better_than_threshold"] == 0.37
    assert (rag.top_k, rag.chunk_top_k) == (13, 7)
    assert (rag.max_entity_tokens, rag.max_relation_tokens, rag.max_total_tokens) == (1111, 2222, 3333)


def test_settings_no_longer_export_lightrag_env_vars(monkeypatch):
    """載入設定不再寫入 LightRAG 的環境變數：那些寫入從未生效，只會製造「看起來有設」的假象。"""
    import os
    from src.config.settings import Settings

    names = ("LLM_TIMEOUT", "COSINE_THRESHOLD", "CHUNK_TOP_K", "MAX_TOTAL_TOKENS", "NUM_CTX", "WORKING_DIR")
    for name in names:
        monkeypatch.delenv(name, raising=False)
    Settings.load()
    assert [n for n in names if n in os.environ] == []


def _current_meta():
    return {
        "provider": settings.llm.embedding.provider.lower(),
        "model": settings.llm.embedding.model,
        "dim": settings.llm.embedding.dim,
    }


def test_new_workspace_records_embedding_meta(tmp_path):
    factory._check_embedding_meta(str(tmp_path), settings.llm.embedding.provider.lower())
    stored = json.loads((tmp_path / factory.EMBEDDING_META_FILE).read_text(encoding="utf-8"))
    assert stored == _current_meta()


def test_vectors_without_meta_refuse_to_start(tmp_path):
    """已有向量卻沒有紀錄時不能假設就是目前的模型，否則同維度換模型會默默混用向量。"""
    (tmp_path / "vdb_entities.json").write_text("{}", encoding="utf-8")
    with pytest.raises(RuntimeError, match="reindex_workspace --fresh"):
        factory._check_embedding_meta(str(tmp_path), settings.llm.embedding.provider.lower())
    assert not (tmp_path / factory.EMBEDDING_META_FILE).exists()


def test_meta_mismatch_refuses_to_start(tmp_path):
    (tmp_path / "vdb_entities.json").write_text("{}", encoding="utf-8")
    other = {**_current_meta(), "model": "some-other-model"}
    (tmp_path / factory.EMBEDDING_META_FILE).write_text(json.dumps(other), encoding="utf-8")
    with pytest.raises(RuntimeError, match="混用不同嵌入模型"):
        factory._check_embedding_meta(str(tmp_path), settings.llm.embedding.provider.lower())
