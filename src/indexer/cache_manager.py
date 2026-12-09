import asyncio
import inspect
from lightrag import LightRAG
from src.utils.logger import logger

# 只有這兩類快取的 original_prompt 是使用者查詢本身（見 lightrag/operate.py 的 save_to_cache 呼叫）。
# extract / summary 快取的 original_prompt 是含新聞原文的完整抽取 prompt，絕不可因查詢失敗而失效，
# 否則重建/續傳時會白白重打 LLM。
QUERY_CACHE_TYPES = ("query", "keywords")

# 舊版失效機制把項目改名為 DELETED_<時間>_<key> 保留，造成快取檔只增不減；遇到時順手清掉。
LEGACY_DELETED_PREFIX = "DELETED_"


class LightRAGCacheManager:
    """
    專職安全管理 LightRAG 的快取失效與同步，防止 Race Condition
    """
    def __init__(self, rag_instance: LightRAG):
        self.rag = rag_instance
        self._lock = asyncio.Lock()

    async def invalidate_query_cache(self, query: str):
        """
        刪除「與此查詢完全相同」的 query / keywords 快取，並透過官方機制同步寫入實體檔案。
        """
        if not self.rag or not hasattr(self.rag, "llm_response_cache"):
            logger.warning("LightRAG 尚未初始化或無有效的 llm_response_cache 快取實例")
            return

        cache_store = self.rag.llm_response_cache

        if not hasattr(cache_store, "_data"):
            logger.warning("當前版本的 LightRAG 不支援讀取 _data")
            return

        target = (query or "").strip()
        if not target:
            return

        async with self._lock:
            # 取快照再掃描，避免迭代中途被其他協程修改
            snapshot = list(cache_store._data.items())

            keys_to_delete = [
                key
                for key, value in snapshot
                if key.startswith(LEGACY_DELETED_PREFIX)
                or (
                    value.get("cache_type") in QUERY_CACHE_TYPES
                    and (value.get("original_prompt") or "").strip() == target
                )
            ]

            if not keys_to_delete:
                logger.info(f"[快取失效作業] 未找到查詢 '{target}' 的有效快取")
                return

            try:
                # 官方 delete() 會取得 storage lock 並設定 update flag，index_done_callback 才會真正落盤
                await cache_store.delete(keys_to_delete)

                res = cache_store.index_done_callback()
                if inspect.isawaitable(res):
                    await res

                logger.info(
                    "[快取失效作業] 已刪除 {n} 筆快取：\n{keys}",
                    n=len(keys_to_delete),
                    keys="\n".join(f"  - {k}" for k in keys_to_delete),
                )
            except Exception as e:
                logger.error(f"執行快取失效作業失敗: {e}", exc_info=True)
                raise
