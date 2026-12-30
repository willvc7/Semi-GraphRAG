from functools import partial
from typing import List
from lightrag import LightRAG, QueryParam
from src.config.settings import settings
from src.ingestion.models import SemiconductorDocument
from src.utils.logger import logger, force_hijack_loggers

from src.indexer.factory import create_lightrag_instance, llm_generation_kwargs
from src.indexer.cache_manager import LightRAGCacheManager


RESPONSE_TYPES = {
    "short": "Single Paragraph",
    "bullets": "Bullet Points",
    "detailed": "Multiple Paragraphs",
}


class QueryFailedError(RuntimeError):
    """LightRAG 查詢失敗（嵌入或 LLM 服務錯誤）；訊息是 LightRAG 回報的原始錯誤。

    LightRAG 的 aquery 會吞掉例外、只回傳 None，呼叫端分不出是 Ollama 沒開、配額用盡還是模型過載，
    所以 query 改呼叫 aquery_llm，失敗時把原始訊息包成這個例外拋出。
    """


class GraphIndexer:
    """
    半導體知識圖譜索引引擎
    """
    _instance = None
    _initialized = False

    def __new__(cls):
        if cls._instance is None:
            cls._instance = super().__new__(cls)
        return cls._instance

    def __init__(self):
        if hasattr(self, '_initialized_once'):
            return
            
        self._initialized_once = True
        self.work_dir = settings.working_dir
        self.rag: LightRAG = None
        self.cache_manager: LightRAGCacheManager = None
        
        logger.info(f"GraphIndexer singleton instance created (Provider: {settings.llm.provider.lower()})")

    @property
    def is_ready(self) -> bool:
        return self._initialized

    async def close(self):
        """伺服器關閉時呼叫 LightRAG 官方的 finalize_storages()。

        目前的 JSON / NetworkX / nano-vectordb 儲存在每次查詢、刪快取、編輯後都會立即落盤，
        這裡主要是照 LightRAG 的生命週期收尾；換成資料庫型儲存（Postgres、Neo4j）時會關閉連線池。
        """
        if not self._initialized or self.rag is None:
            return
        await self.rag.finalize_storages()
        self._initialized = False
        logger.info("LightRAG storages finalized")

    async def ensure_initialized(self):
        """確保 LightRAG 已正確初始化"""
        if self._initialized:
            return
        
        logger.info("Starting LightRAG full initialization...")
        
        try:
            if self.rag is None:
                self.rag = create_lightrag_instance(self.work_dir)
                self.cache_manager = LightRAGCacheManager(self.rag)
            
            force_hijack_loggers()
            await self.rag.initialize_storages()
            force_hijack_loggers()
            logger.info("rag.initialize_storages() completed")
            
            try:
                from lightrag.kg.shared_storage import initialize_pipeline_status
                await initialize_pipeline_status()
                logger.info("initialize_pipeline_status completed")
            except Exception as e:
                logger.error(f"Pipeline status initialization failed: {e}")
                raise
                
            if hasattr(self.rag, 'doc_status') and hasattr(self.rag.doc_status, 'initialize'):
                await self.rag.doc_status.initialize()
                logger.info("doc_status initialized")
            
            force_hijack_loggers()
            self._initialized = True
            logger.info("LightRAG fully initialized successfully")
            
        except Exception as e:
            logger.error(f"LightRAG initialization failed: {e}", exc_info=True)
            raise

    async def invalidate_query_cache(self, query: str):
        """
        將快取失效作業委託給快取管理器
        """
        await self.ensure_initialized()
        await self.cache_manager.invalidate_query_cache(query)

    async def purge_duplicate_markers(self) -> int:
        """刪除 LightRAG 的重複送件紀錄（doc_status 中 id 為 dup-* 的 failed 紀錄）。

        LightRAG 1.4.16 每次收到已存在的內容，都會以 hash(doc_id + 本次 track_id) 新增一筆
        status=failed 的 dup-* 紀錄（只是記錄「這次送件重複」，沒有任何內容要處理）。
        id 每次不同，所以重複送件會讓 failed 數量無限累積，誤導「是否還有失敗文件」的判斷。
        """
        await self.ensure_initialized()
        from lightrag.base import DocStatus

        failed = await self.rag.doc_status.get_docs_by_status(DocStatus.FAILED)
        dup_ids = [doc_id for doc_id in failed if doc_id.startswith("dup-")]
        if dup_ids:
            await self.rag.doc_status.delete(dup_ids)
            await self.rag.doc_status.index_done_callback()
            logger.info(f"Purged {len(dup_ids)} duplicate-submission marker(s) from doc_status")
        return len(dup_ids)

    async def submitted_file_paths(self) -> set[str]:
        """已送進 LightRAG 的文件來源（file_path，即新聞 URL），不分狀態。"""
        await self.ensure_initialized()
        from lightrag.base import DocStatus

        docs = await self.rag.doc_status.get_docs_by_statuses(list(DocStatus))
        return {d.file_path for d in docs.values() if getattr(d, "file_path", None)}

    async def unindexed_errors(self) -> list[str]:
        """沒有索引成功的文件（failed / pending / processing）各自的錯誤訊息；全部成功時為空。

        LightRAG 的 ainsert 與續跑不會因單篇抽取或嵌入失敗而拋例外，只記在 doc_status，
        呼叫端要自己查，否則全部失敗也會回報成功。
        """
        await self.ensure_initialized()
        from lightrag.base import DocStatus

        docs = await self.rag.doc_status.get_docs_by_statuses(
            [DocStatus.FAILED, DocStatus.PENDING, DocStatus.PROCESSING]
        )
        return [d.error_msg or "" for doc_id, d in docs.items() if not doc_id.startswith("dup-")]

    async def resume_stuck_docs(self) -> int:
        """
        續傳處理 LightRAG storage 中卡住的文件（PENDING / FAILED / PROCESSING）。

        中斷（程序 crash、quota 失敗等）後殘留的文件狀態皆落在 doc_status，
        LightRAG 每次處理都會把通過一致性檢查的 failed/processing 重設為 pending
        並重新抽取。此方法讓「即使沒有新文件」的擷取觸發也能把先前卡住的文件排隊續跑。

        回傳本次排入續傳的文件數量（非終端狀態 doc 總數）。
        """
        await self.ensure_initialized()

        stuck_count = 0
        try:
            # dup-* 紀錄不是待處理文件，先清掉，計數與續跑才準確
            await self.purge_duplicate_markers()
        except Exception as e:
            logger.warning(f"Failed to purge duplicate markers: {e}")
        try:
            from lightrag.base import DocStatus
            counts = await self.rag.doc_status.get_status_counts()
            stuck_count = int(counts.get(DocStatus.PENDING.value, 0) or 0) \
                + int(counts.get(DocStatus.FAILED.value, 0) or 0) \
                + int(counts.get(DocStatus.PROCESSING.value, 0) or 0)
        except Exception as e:
            logger.warning("Failed to query doc_status counts: {e}", e=str(e), exc_info=True)

        if stuck_count:
            logger.info(f"Resuming {stuck_count} stuck LightRAG document(s)")

        try:
            await self.rag.apipeline_process_enqueue_documents()
        except Exception as e:
            logger.error(f"LightRAG resume pass failed: {e}", exc_info=True)
            raise

        return stuck_count

    async def normalize_graph(self, prune: bool = False, dry_run: bool = False) -> dict:
        """抽取後正規化：別名合併、舊類型修正，prune=True 時剔除 schema 外節點。"""
        from src.indexer.normalizer import apply_normalization, build_plan_from_rag

        await self.ensure_initialized()
        plan = await build_plan_from_rag(self.rag)
        summary = plan.summary()
        logger.info(f"[normalize] 計畫：{summary}")
        if dry_run:
            return {"plan": summary, "detail": plan}
        stats = await apply_normalization(self.rag, plan, prune=prune)
        return {"plan": summary, **stats}

    async def ingest_documents(self, documents: List[SemiconductorDocument]):
        """
        灌入半導體文檔資料
        """

        if not documents:
            logger.warning("No documents to ingest")
            return

        valid_docs = [doc for doc in documents if doc.content and doc.content.strip()]
        
        if not valid_docs:
            logger.warning("All documents are empty")
            return

        contents = [doc.content.strip() for doc in valid_docs]
        urls = [doc.source_url for doc in valid_docs]

        logger.info(f"Starting ingestion of {len(contents)} documents...")
        await self.ensure_initialized()

        try:
            await self.rag.ainsert(
                input=contents,
                file_paths=urls
            )
            logger.info(f"Ingestion completed: {len(contents)} documents")
        except Exception as e:
            logger.error(f"Ingestion failed: {e}", exc_info=True)
            raise

    async def query(self, query: str, **kwargs):
        """
        執行圖譜檢索與 RAG 查詢
        """
        await self.ensure_initialized()
        try:
            rag_cfg = settings.llm.rag
            # 檢索參數必須明確傳入：QueryParam 的預設值在 import lightrag 時就從環境變數讀定，
            # 不傳就是 LightRAG 預設值，settings.yaml 的設定不會生效。
            param = QueryParam(
                mode=kwargs.get("mode", rag_cfg.mode),
                only_need_context=kwargs.get("only_need_context", False),
                user_prompt=settings.prompts.user_prompt,
                enable_rerank=False,  # 未接 rerank 模型；不明確關閉的話 LightRAG 預設為開，每次查詢都會警告
                top_k=rag_cfg.top_k,
                chunk_top_k=rag_cfg.chunk_top_k,
                max_entity_tokens=rag_cfg.max_entity_tokens,
                max_relation_tokens=rag_cfg.max_relation_tokens,
                max_total_tokens=rag_cfg.max_total_tokens,
            )
            
            response_length = kwargs.pop("response_length", None)
            if response_length:
                param.response_type = RESPONSE_TYPES[response_length]

            temperature = kwargs.pop("temperature", None)
            if temperature is not None:
                # 包住 rag.llm_model_func（已套用 max_async 限流）再覆寫生成參數，並發上限照樣有效。
                # 查詢快取鍵不含溫度：同一題重問會直接用快取，不論溫度（刻意的取捨，換溫度只影響新問題）。
                param.model_func = partial(
                    self.rag.llm_model_func,
                    _priority=5,
                    **llm_generation_kwargs(settings.llm.provider.lower(), temperature),
                )

            for key, value in kwargs.items():
                if key not in ["mode", "only_need_context", "user_prompt"]:
                    setattr(param, key, value)
                    
            result = await self.rag.aquery_llm(query, param)
            if result.get("status") == "failure":
                raise QueryFailedError(result.get("message") or "Query failed")
            llm_response = result.get("llm_response") or {}
            if llm_response.get("is_streaming"):
                return llm_response.get("response_iterator")
            return llm_response.get("content", "")
        except QueryFailedError:
            raise  # LightRAG 已記錄錯誤，不重複寫 traceback
        except Exception as e:
            logger.error(f"Query failed: {e}", exc_info=True)
            raise