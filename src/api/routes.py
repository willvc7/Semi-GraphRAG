from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query

from src.api.entities import router as entities_router
from src.api.upload import router as upload_router
from src.api.admin import router as admin_router
from src.api.models import SearchRequest, SearchResponse, IngestRequest
from src.api.security import ADMIN_RESPONSES, require_admin
from src.services.search_service import SearchService, get_search_service
from src.tasks.ingest import run_ingestion_pipeline
from src.services.job_service import job_service
from src.config.settings import settings

from src.services.graph_service import GraphService
from src.utils.logger import logger

router = APIRouter()
router.include_router(entities_router)
router.include_router(upload_router)
router.include_router(admin_router)

@router.post(
    "/search",
    response_model=SearchResponse,
    tags=["問答"],
    summary="提問並取得附來源的回答",
    responses={
        404: {"description": "only_need_context 為 true 時，找不到相關的上下文"},
        500: {"description": "重試後仍沒有通過引用驗證的回答，或發生未預期的錯誤"},
        502: {"description": "LLM 或嵌入服務錯誤，例如配額用盡、Ollama 未啟動"},
        503: {"description": "尚未擷取任何新聞，無法驗證引用"},
    },
)
async def search_graph(
    request: SearchRequest,
    search_service: SearchService = Depends(get_search_service)
):
    """檢索圖譜並生成回答。回答中的每個引用都必須對應到語料中的新聞，否則重試，仍失敗則拒絕作答。"""
    query_params = request.model_dump(exclude_none=True)

    return await search_service.execute_search(request.query, **query_params)

@router.get("/graph/export", tags=["圖譜"], summary="匯出圖譜的節點與關係")
async def export_graph(
    graph_service: GraphService = Depends(),
    mode: Literal["full", "core"] = Query(default="full"),
    top_companies: int = Query(default=30, ge=1, le=500),
):
    """匯出知識圖譜；mode=core 回傳分類 + 度數前 K 公司的核心子圖，mode=full 回傳完整圖。"""
    return await graph_service.export_hybrid_graph(mode=mode, top_companies=top_companies)


@router.post("/ingest/trigger", tags=["擷取"], summary="觸發新聞擷取", dependencies=[Depends(require_admin)], responses=ADMIN_RESPONSES)
async def trigger_ingest(
    request: IngestRequest
):
    """依目前生效的來源在背景擷取新聞並建立索引，回傳 job_id 供查詢狀態。"""
    logger.info(f"Triggering data ingestion, source: {request.source_type}")

    async def _run(job_id: str) -> dict:
        return await run_ingestion_pipeline(job_id=job_id)

    job_id = await job_service.submit(request.source_type, _run)
    return {
        "status": "success",
        "message": "Ingestion pipeline triggered in background.",
        "job_id": job_id,
    }


@router.get(
    "/ingest/jobs/{job_id}",
    tags=["擷取"],
    summary="查詢單一擷取工作",
    responses={404: {"description": "指定的擷取工作不存在"}},
)
async def get_ingest_job(job_id: str):
    """查詢單一擷取工作的狀態。"""
    record = job_service.get(job_id)
    if not record:
        raise HTTPException(status_code=404, detail="指定的擷取工作不存在")
    return record.to_dict()


@router.get("/ingest/jobs", tags=["擷取"], summary="列出最近的擷取工作")
async def list_ingest_jobs(limit: int = Query(default=20, ge=1, le=100)):
    """列出最近的擷取工作（新→舊）。"""
    return {"jobs": job_service.recent(limit)}


@router.get("/ingest/sources", tags=["擷取"], summary="取得目前生效的資料來源")
async def get_ingest_sources():
    """回傳目前可用的資料來源設定，供前端決定「執行擷取」按鈕是否可用。"""
    rss_feeds = settings.scrapers.get("rss_feeds") or []
    csv_files = settings.scrapers.get("csv_files") or []
    seed_entities = settings.ontology.get("seed_entities") or []
    return {
        "rss_feeds": rss_feeds,
        "csv_files": csv_files,
        "seed_entity_count": len(seed_entities),
        "has_sources": bool(rss_feeds or csv_files),
    }