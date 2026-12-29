"""GET /health：服務與相依元件的狀態，供 Docker healthcheck 與部署監控使用。

只有索引未初始化才回 503。Ollama 沒開或語料為空回 200 + degraded：
重啟容器解決不了這兩件事，不該因此被判定為不健康。回應不含位址、路徑等內部資訊。
不探測雲端 LLM（會消耗配額）。
"""
import ollama
from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse

from src.config.settings import settings
from src.indexer.engine import GraphIndexer
from src.query.doc_repository import DocumentRepository, get_document_repository
from src.services.search_service import get_indexer
from src.utils.logger import logger

EMBEDDER_TIMEOUT_SECONDS = 2

router = APIRouter(tags=["系統"])


def _with_tag(model: str) -> str:
    return model if ":" in model else f"{model}:latest"


async def check_embedder() -> str:
    """回傳 ok / unreachable / model_missing；非 Ollama 嵌入回 not_checked。"""
    embedding = settings.llm.embedding
    if embedding.provider.lower() != "ollama":
        return "not_checked"
    try:
        client = ollama.AsyncClient(host=embedding.host or settings.llm.host, timeout=EMBEDDER_TIMEOUT_SECONDS)
        installed = {_with_tag(m.model) for m in (await client.list()).models}
    except Exception as e:
        logger.warning(f"健康檢查：嵌入服務無法連線（{type(e).__name__}）")
        return "unreachable"
    return "ok" if _with_tag(embedding.model) in installed else "model_missing"


@router.get("/health", summary="檢查服務狀態", responses={503: {"description": "索引尚未初始化"}})
async def health(
    indexer: GraphIndexer = Depends(get_indexer),
    doc_repo: DocumentRepository = Depends(get_document_repository),
):
    """回報索引、語料與嵌入服務的狀態；Ollama 未啟動或語料為空時回 200 與 degraded。"""
    documents = await doc_repo.document_count()
    checks = {
        "index": "ok" if indexer.is_ready else "not_initialized",
        "corpus": {"status": "ok" if documents else "empty", "documents": documents},
        "embedder": await check_embedder(),
    }

    if not indexer.is_ready:
        status = "unavailable"
    elif documents and checks["embedder"] in ("ok", "not_checked"):
        status = "ok"
    else:
        status = "degraded"

    return JSONResponse(
        status_code=503 if status == "unavailable" else 200,
        content={"status": status, "checks": checks},
    )