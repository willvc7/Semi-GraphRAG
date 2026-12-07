import os
from functools import partial
from lightrag import LightRAG
from lightrag.utils import EmbeddingFunc
from src.config.settings import settings
from src.indexer.extraction_prompt import STRICT_ENTITY_TYPES, apply_strict_extraction_prompt
from src.utils.logger import logger, force_hijack_loggers

def create_lightrag_instance(work_dir: str) -> LightRAG:
    """
    建立與配置 LightRAG 實例
    """
    os.makedirs(work_dir, exist_ok=True)
    llm_provider = settings.llm.provider.lower()
    
    if llm_provider == "gemini":
        from lightrag.llm.gemini import gemini_model_complete, gemini_embed
        import asyncio
        gemini_semaphore = asyncio.Semaphore(1)

        async def gemini_llm_func(
            prompt, system_prompt=None, history_messages=[], keyword_extraction=False, **kwargs
        ) -> str:
            async with gemini_semaphore:
                return await gemini_model_complete(
                    prompt,
                    system_prompt=system_prompt,
                    history_messages=history_messages,
                    api_key=getattr(settings.llm, "api_key", None) or os.getenv("GEMINI_API_KEY"),
                    model_name=settings.llm.model,
                    **kwargs
                )
            
        llm_model_func = gemini_llm_func
        
        embedding_func = EmbeddingFunc(
            embedding_dim=settings.llm.embedding.dim,
            max_token_size=settings.llm.embedding.max_token_size,
            model_name=settings.llm.embedding.model,
            func=partial(
                gemini_embed.func,
                api_key=getattr(settings.llm, "api_key", None) or os.getenv("GEMINI_API_KEY"),
                model=settings.llm.embedding.model
            )
        )
        
        llm_model_kwargs = {
            "options": {
                "temperature": settings.llm.temperature
            },
            "async_max_remote_call": 1 
        }
    elif llm_provider == "ollama":
        from lightrag.llm.ollama import ollama_model_complete, ollama_embed
        llm_model_func = ollama_model_complete

        embedding_func = EmbeddingFunc(
            embedding_dim=settings.llm.embedding.dim,
            max_token_size=settings.llm.embedding.max_token_size,
            model_name=settings.llm.embedding.model,
            func=partial(
                ollama_embed, 
                embed_model=settings.llm.embedding.model,
                host=settings.llm.host
            )
        )
        
        llm_model_kwargs = {
            "host": settings.llm.host,
            "options": {
                "num_ctx": settings.llm.num_ctx,
                "temperature": settings.llm.temperature
            }
        }
    else:
        logger.warning(f"未知 Provider: {llm_provider}")
        raise ValueError(f"尚未支援的 LLM Provider: {llm_provider}")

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
        chunk_overlap_token_size=settings.llm.rag.overlap
    )


    try:
        force_hijack_loggers()
    except ImportError as e:
        logger.warning(f"無法執行 force_hijack_loggers: {e}")

    # 覆寫 LightRAG 內建泛用抽取 prompt，改以嚴格供應鏈型別（company/technology/event）。
    apply_strict_extraction_prompt()

    return rag_instance