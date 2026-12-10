import asyncio
from functools import partial

import pytest
from lightrag.utils import priority_limit_async_func_call
from pydantic import ValidationError

from src.api.models import SearchRequest
from src.indexer.engine import RESPONSE_TYPES
from src.indexer.factory import llm_generation_kwargs


def test_generation_kwargs_per_provider(monkeypatch):
    from src.config.settings import settings

    monkeypatch.setattr(settings.llm, "num_ctx", 4096)
    # Gemini 只認 generation_config；寫成 options 會被靜默丟棄
    assert llm_generation_kwargs("gemini", 0.3) == {"generation_config": {"temperature": 0.3}}
    # Ollama 的 options 會整個被覆寫，num_ctx 必須一起帶
    assert llm_generation_kwargs("ollama", 0.3) == {"options": {"num_ctx": 4096, "temperature": 0.3}}
    with pytest.raises(ValueError):
        llm_generation_kwargs("openai", 0.3)


async def test_per_query_override_reaches_llm_through_limiter():
    """單次查詢的溫度覆寫要穿過 LightRAG 的限流包裝，取代建立時綁定的預設值。"""
    seen = []

    async def fake_llm(prompt, **kwargs):
        seen.append(kwargs)
        return "ok"

    wrapped = priority_limit_async_func_call(1, llm_timeout=30, queue_name="test")(
        partial(fake_llm, hashing_kv=None, **llm_generation_kwargs("gemini", 0.2))
    )
    await wrapped("q")
    await partial(wrapped, _priority=5, **llm_generation_kwargs("gemini", 0.9))("q", keyword_extraction=True)

    assert seen[0]["generation_config"] == {"temperature": 0.2}
    assert seen[1]["generation_config"] == {"temperature": 0.9}
    assert seen[1]["keyword_extraction"] is True


def test_response_types_are_lightrag_native_values():
    assert RESPONSE_TYPES == {
        "short": "Single Paragraph",
        "bullets": "Bullet Points",
        "detailed": "Multiple Paragraphs",
    }


@pytest.mark.parametrize(
    "payload",
    [
        {"query": "x", "temperature": 1.5},
        {"query": "x", "temperature": -0.1},
        {"query": "x", "response_length": "long"},
        {"query": "x", "mode": "bypass"},  # bypass 不檢索，回答不可能有可驗證的引用
        {"query": ""},
    ],
)
def test_search_request_rejects_invalid_params(payload):
    with pytest.raises(ValidationError):
        SearchRequest(**payload)


def test_search_request_omits_unset_params():
    request = SearchRequest(query="台積電", temperature=0, response_length="bullets")
    # temperature=0 是合法值，不可被當成「未設定」丟掉
    assert request.model_dump(exclude_none=True) == {"query": "台積電", "temperature": 0, "response_length": "bullets"}
