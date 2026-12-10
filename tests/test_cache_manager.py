"""查詢失敗時只能清 query / keywords 快取；extract / summary 含新聞原文的抽取結果，清掉就得重打 LLM。"""
from types import SimpleNamespace

from src.indexer.cache_manager import LightRAGCacheManager

QUERY = "台積電的設備供應商？"


class FakeCacheStore:
    def __init__(self, data):
        self._data = dict(data)
        self.flushed = 0

    async def delete(self, keys):
        for key in keys:
            self._data.pop(key, None)

    async def index_done_callback(self):
        self.flushed += 1


def entry(cache_type, prompt=QUERY):
    return {"cache_type": cache_type, "original_prompt": prompt, "return": "..."}


async def test_only_query_and_keywords_entries_of_this_query_are_removed():
    store = FakeCacheStore(
        {
            "local:query:1": entry("query"),
            "local:keywords:2": entry("keywords", f"  {QUERY}  "),  # 前後空白視為同一查詢
            "default:extract:3": entry("extract"),  # 抽取快取：絕不可刪
            "default:summary:4": entry("summary"),
            "local:query:5": entry("query", "別的問題"),
            "DELETED_20260101_local:query:6": entry("query", "舊版殘留"),  # 舊版改名保留的項目順手清掉
        }
    )
    await LightRAGCacheManager(SimpleNamespace(llm_response_cache=store)).invalidate_query_cache(QUERY)

    assert sorted(store._data) == ["default:extract:3", "default:summary:4", "local:query:5"]
    assert store.flushed == 1  # 要呼叫 index_done_callback 才會真正落盤


async def test_nothing_to_delete_does_not_flush():
    store = FakeCacheStore({"default:extract:3": entry("extract")})
    await LightRAGCacheManager(SimpleNamespace(llm_response_cache=store)).invalidate_query_cache(QUERY)
    assert list(store._data) == ["default:extract:3"]
    assert store.flushed == 0


async def test_blank_query_is_ignored():
    store = FakeCacheStore({"local:query:1": entry("query", "")})
    await LightRAGCacheManager(SimpleNamespace(llm_response_cache=store)).invalidate_query_cache("   ")
    assert list(store._data) == ["local:query:1"]
