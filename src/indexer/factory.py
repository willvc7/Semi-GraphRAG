import json
import os
from functools import partial
from lightrag import LightRAG
from lightrag.utils import EmbeddingFunc
from src.config.settings import settings
from src.indexer.extraction_prompt import STRICT_ENTITY_TYPES, apply_strict_extraction_prompt
from src.utils.logger import logger, force_hijack_loggers

EMBEDDING_META_FILE = "embedding_meta.json"


def _gemini_api_key() -> str | None:
    return getattr(settings.llm, "api_key", None) or os.getenv("GEMINI_API_KEY")


def llm_generation_kwargs(provider: str, temperature: float) -> dict:
    """依 provider 組出帶溫度的 LLM 呼叫參數。

    建立 LightRAG 時當作 llm_model_kwargs，單次查詢要換溫度時也用它覆寫（同名 kwargs 會取代整個 dict，
    所以 Ollama 的 options 必須連 num_ctx 一起給）。
    """
    if provider == "gemini":
        # Gemini 介面只認 generation_config；寫在 options（Ollama 的格式）會被 **_ 靜默丟棄
        return {"generation_config": {"temperature": temperature}}
    if provider == "ollama":
        return {"options": {"num_ctx": settings.llm.num_ctx, "temperature": temperature}}
    raise ValueError(f"尚未支援的 LLM Provider: {provider}")


def _build_llm(provider: str):
    """依 settings.llm.provider 建立 LLM 函式與其參數（與嵌入的 provider 各自獨立）。"""
    if provider == "gemini":
        from lightrag.llm.gemini import gemini_model_complete

        # 不另加 semaphore：LightRAG 已用 priority_limit_async_func_call(llm_model_max_async)
        # 包住 llm_model_func，並發上限統一由 settings.llm.max_async 控制。
        # 舊版在這裡寫死 Semaphore(1)，讓 max_async 調高也不會生效。
        async def gemini_llm_func(
            prompt, system_prompt=None, history_messages=None, keyword_extraction=False, **kwargs
        ) -> str:
            return await gemini_model_complete(
                prompt,
                system_prompt=system_prompt,
                history_messages=history_messages or [],
                # 必須轉傳：LightRAG 關鍵字抽取以此啟用 Gemini 的 JSON 回應模式
                keyword_extraction=keyword_extraction,
                api_key=_gemini_api_key(),
                model_name=settings.llm.model,
                **kwargs
            )

        return gemini_llm_func, llm_generation_kwargs(provider, settings.llm.temperature)

    if provider == "ollama":
        from lightrag.llm.ollama import ollama_model_complete
        return ollama_model_complete, {
            "host": settings.llm.host,
            **llm_generation_kwargs(provider, settings.llm.temperature),
        }

    raise ValueError(f"尚未支援的 LLM Provider: {provider}")


def _build_embedding(provider: str) -> EmbeddingFunc:
    """依 settings.llm.embedding.provider 建立嵌入函式。

    舊版只看 llm.provider，embedding.provider 形同虛設，無法「LLM 用雲端、嵌入用本地」。
    """
    emb = settings.llm.embedding
    if provider == "gemini":
        from lightrag.llm.gemini import gemini_embed
        func = partial(gemini_embed.func, api_key=_gemini_api_key(), model=emb.model)
    elif provider == "ollama":
        from lightrag.llm.ollama import ollama_embed
        func = partial(ollama_embed.func, embed_model=emb.model, host=emb.host or settings.llm.host)
    else:
        raise ValueError(f"尚未支援的 Embedding Provider: {provider}")

    return EmbeddingFunc(
        embedding_dim=emb.dim,
        max_token_size=emb.max_token_size,
        model_name=emb.model,
        func=func,
    )


def _check_embedding_meta(work_dir: str, provider: str) -> None:
    """workspace 的向量必須全部來自同一個嵌入模型。

    nano-vectordb 只在維度不同時報錯；換成同維度的其他模型會默默混用新舊向量，
    檢索結果失準卻不報錯。因此把建立時的模型記在 workspace，續跑時比對，不符就中止。
    """
    current = {"provider": provider, "model": settings.llm.embedding.model, "dim": settings.llm.embedding.dim}
    meta_path = os.path.join(work_dir, EMBEDDING_META_FILE)
    has_vectors = any(f.startswith("vdb_") for f in os.listdir(work_dir))

    if os.path.exists(meta_path):
        with open(meta_path, "r", encoding="utf-8") as f:
            stored = json.load(f)
        if stored != current:
            raise RuntimeError(
                f"workspace 的向量由 {stored} 建立，目前設定為 {current}。"
                "混用不同嵌入模型會讓檢索失準；請改回原設定，或執行 "
                "`uv run python -m src.tasks.reindex_workspace --fresh` 以新模型重建。"
            )
        return

    # 已有向量卻沒有紀錄：無從得知向量出自哪個模型。舊版在這裡假設「就是目前設定」並寫入紀錄，
    # 之後同維度換模型就再也偵測不到——正好放行了這個檢查要防的情況，所以改為拒絕啟動。
    if has_vectors:
        raise RuntimeError(
            f"workspace {work_dir} 已有向量（vdb_*.json）但沒有 {EMBEDDING_META_FILE}，無法確認向量出自哪個嵌入模型。"
            "請執行 `uv run python -m src.tasks.reindex_workspace --fresh` 以目前設定重建；"
            f"若確定既有向量就是目前設定 {current} 產生的，可手動建立 {meta_path} 寫入這組值。"
        )

    # 全新 workspace：以目前設定為準寫入
    with open(meta_path, "w", encoding="utf-8") as f:
        json.dump(current, f, ensure_ascii=False, indent=2)


def create_lightrag_instance(work_dir: str) -> LightRAG:
    """
    建立與配置 LightRAG 實例
    """
    os.makedirs(work_dir, exist_ok=True)
    llm_provider = settings.llm.provider.lower()
    embedding_provider = settings.llm.embedding.provider.lower()

    llm_model_func, llm_model_kwargs = _build_llm(llm_provider)
    embedding_func = _build_embedding(embedding_provider)
    _check_embedding_meta(work_dir, embedding_provider)
    logger.info(f"LightRAG providers: LLM={llm_provider}, embedding={embedding_provider} ({settings.llm.embedding.model})")

    # 實例化 LightRAG
    rag_instance = LightRAG(
        working_dir=work_dir,
        embedding_func=embedding_func,
        llm_model_func=llm_model_func,
        llm_model_name=settings.llm.model,
        llm_model_max_async=settings.llm.max_async,
        llm_model_kwargs=llm_model_kwargs, 
        addon_params={
            # 此版 LightRAG 不讀取 prompt_dir / entity_type_prompt_file（死設定，已移除）。
            # 嚴格抽取提示詞改由 apply_strict_extraction_prompt() 直接覆寫 PROMPTS。
            "entity_types": STRICT_ENTITY_TYPES,
            "language": "zh-TW"
        },

        chunk_token_size=settings.llm.rag.chunk_size,
        chunk_overlap_token_size=settings.llm.rag.overlap,

        # 以下欄位的 dataclass 預設值在 import lightrag 時就從環境變數讀定（lightrag 比 settings 先載入），
        # 不明確傳入就會停在 LightRAG 預設（timeout 180 秒、門檻 0.2），設定檔的值完全不生效。
        default_llm_timeout=settings.llm.timeout_seconds,
        # LightRAG 另有 int 型別的 `cosine_threshold` 欄位，傳小數會被丟棄；真正生效的是這個 float 欄位
        cosine_better_than_threshold=settings.llm.rag.cosine_threshold,
        top_k=settings.llm.rag.top_k,
        chunk_top_k=settings.llm.rag.chunk_top_k,
        max_entity_tokens=settings.llm.rag.max_entity_tokens,
        max_relation_tokens=settings.llm.rag.max_relation_tokens,
        max_total_tokens=settings.llm.rag.max_total_tokens,
    )


    try:
        force_hijack_loggers()
    except ImportError as e:
        logger.warning(f"無法執行 force_hijack_loggers: {e}")

    # 覆寫 LightRAG 內建泛用抽取 prompt，改用 src/indexer/schema.py 的供應鏈 schema。
    apply_strict_extraction_prompt()

    return rag_instance