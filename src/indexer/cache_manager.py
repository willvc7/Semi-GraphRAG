import asyncio
import inspect
from datetime import datetime
from lightrag import LightRAG
from src.utils.logger import logger

class LightRAGCacheManager:
    """
    專職安全管理 LightRAG 的快取失效與同步，防止 Race Condition
    """
    def __init__(self, rag_instance: LightRAG):
        self.rag = rag_instance
        self._lock = asyncio.Lock()

    async def invalidate_query_cache(self, query: str):
        """
        修改記憶體快取，並透過官方機制同步寫入實體檔案。
        """
        if not self.rag or not hasattr(self.rag, "llm_response_cache"):
            logger.warning("LightRAG 尚未初始化或無有效的 llm_response_cache 快取實例")
            return
        
        cache_store = self.rag.llm_response_cache

        if not hasattr(cache_store, "_data"):
            logger.warning("當前版本的 LightRAG 不支援直接修改 _data")
            return

        # 使用非同步鎖保護 Critical Section，避免多執行緒/協程操作 _data 字典衝突
        async with self._lock:
            now_str = datetime.now().strftime("%Y%m%d_%H%M%S")
            
            # 1. 先把要刪除與要新增的資料整理出來
            keys_to_delete = []
            data_to_upsert = {}
            matched_logs = []
            
            for key, value in cache_store._data.items():
                original_prompt = value.get("original_prompt", "")
                
                if query in original_prompt and not key.startswith("DELETED_"):
                    keys_to_delete.append(key)
                    new_key = f"DELETED_{now_str}_{key}"
                    data_to_upsert[new_key] = value
                    matched_logs.append(f"{key} -> {new_key}")
            
            if not keys_to_delete:
                logger.info(f"[快取失效作業] 記憶體中未找到包含 '{query}' 的有效快取")
                return
            
            try:
                # 2. 安全地修改記憶體
                for k in keys_to_delete:
                    cache_store._data.pop(k, None)
                
                if hasattr(cache_store, "upsert") and inspect.iscoroutinefunction(cache_store.upsert):
                    await cache_store.upsert(data_to_upsert)
                else:
                    cache_store._data.update(data_to_upsert)
                
                logger.info(f"[快取失效作業] 偵測到並處理匹配項目：\n" + "\n".join([f"  - {log}" for log in matched_logs]))
                
                # 3. 統一交由 LightRAG 官方回呼進行記憶體至實體檔案的同步
                res = cache_store.index_done_callback()
                if inspect.isawaitable(res):
                    await res
                    
                logger.info("[物理寫入成功] 已覆寫實體快取檔案")
            except Exception as e:
                logger.error(f"執行記憶體快取失效作業失敗: {e}", exc_info=True)
                raise