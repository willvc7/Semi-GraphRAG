import asyncio
from typing import List, Optional
from src.utils.errors import classify_service_failure, public_failure_reason
from src.utils.logger import logger
from src.ingestion.scrapers.rss_scraper import RssScraper
from src.ingestion.scrapers.csv_scraper import CsvScraper
from src.ingestion.pipeline import ETLPipeline
from src.config.settings import settings
from src.services.job_service import job_service
from src.services.search_service import indexer_instance

# 全域鎖：同時間只允許一個擷取 pipeline 執行。
# 後到的 trigger 會在此排隊等待，避免併發寫入 processed_docs.jsonl / seen_urls.txt。
_pipeline_lock = asyncio.Lock()

async def _report_progress(job_id: Optional[str], **kwargs) -> None:
    """安全地回報 job 進度；未帶 job_id 或回報失敗時不中斷 pipeline"""
    if not job_id:
        return
    try:
        await job_service.update_progress(job_id, **kwargs)
    except Exception:
        logger.warning("Failed to report job progress (job_id={})", job_id)

async def _job_result(parsed: int, valid: int, resumed: int) -> dict:
    """依文件實際的索引狀態決定成敗。"""
    result = {"status": "success", "parsed": parsed, "valid": valid, "resumed": resumed}
    errors = await indexer_instance.unindexed_errors()
    if errors:
        # reason 會公開回傳，只放認得出來的原因，原始錯誤字串留在日誌
        cause = next(filter(None, map(classify_service_failure, errors)), "詳細原因請查看伺服器日誌。")
        result.update(status="error", reason=f"{len(errors)} 篇文件索引失敗，下次擷取時會自動重試。{cause}")
        logger.error(f"{len(errors)} document(s) not indexed after ingestion")
    return result

async def _run_pipeline_locked(
    feed_urls: List[str],
    csv_paths: List[str],
    seed_entities: List[str],
    csv_source_type: str,
    job_id: Optional[str],
) -> dict:
    """實際執行擷取 pipeline。呼叫端必須已持有 _pipeline_lock。"""
    await _report_progress(job_id, stage="initializing")
    await indexer_instance.ensure_initialized()

    # Extract
    raw_docs = []

    if feed_urls:
        await _report_progress(job_id, stage="fetching_rss")
        rss_scraper = RssScraper(feed_urls=feed_urls)
        rss_docs = await asyncio.to_thread(rss_scraper.fetch)
        raw_docs.extend(rss_docs)
        logger.info(f"Loaded {len(rss_docs)} documents from RSS feeds.")

    if csv_paths:
        await _report_progress(job_id, stage="fetching_csv")
        csv_scraper = CsvScraper(file_paths=csv_paths, source_type=csv_source_type)
        csv_docs = await asyncio.to_thread(csv_scraper.fetch)
        raw_docs.extend(csv_docs)
        logger.info(f"Loaded {len(csv_docs)} documents from local CSV.")

    resumed = 0
    if not raw_docs:
        logger.warning("No raw documents fetched from any sources.")
        # 即使沒有新文件，仍嘗試續傳先前因中斷而卡住的 LightRAG 文件
        resumed = await indexer_instance.resume_stuck_docs()
        await _report_progress(job_id, parsed=0, valid=0, resumed=resumed)
        return await _job_result(0, 0, resumed)

    # Transform（純過濾，不寫任何 checkpoint 狀態）
    await _report_progress(job_id, stage="etl_filtering", parsed=len(raw_docs))
    pipeline = ETLPipeline(seed_entities=seed_entities)
    valid_docs = await asyncio.to_thread(pipeline.process, raw_docs)

    # Load（先提交給 LightRAG；提交成功才會被標記為已處理）
    submitted = 0
    if valid_docs:
        await _report_progress(job_id, stage="ingesting", valid=len(valid_docs))
        await indexer_instance.ingest_documents(valid_docs)
        submitted = len(valid_docs)
        logger.success(f"Successfully submitted {submitted} documents.")
        # 提交成功就立刻寫入 seen_urls / processed_docs.jsonl（checkpoint）。
        # 不可延到續傳/正規化之後：resume_stuck_docs 失敗會拋例外，若 commit 排在後面，
        # 文件已進 LightRAG 卻不在 processed_docs.jsonl，引用這些文件的回答會全部驗證失敗。
        # 若在此之前中斷，下次執行會重新提交，不會永久遺失。
        pipeline.commit(valid_docs)
    else:
        logger.warning("No valid documents after ETL processing")

    # 續傳先前卡住的文件（quota 失敗 / crash 殘留的 pending/failed/processing）
    resumed = await indexer_instance.resume_stuck_docs()

    # 抽取後正規化（別名合併、舊類型修正）。失敗只記錄，不影響本次擷取結果
    if submitted or resumed:
        await _report_progress(job_id, stage="normalizing")
        try:
            await indexer_instance.normalize_graph()
        except Exception:
            logger.warning("Graph normalization failed; ingestion result is unaffected", exc_info=True)

    await _report_progress(job_id, stage="done", parsed=len(raw_docs), valid=submitted, resumed=resumed)
    return await _job_result(len(raw_docs), submitted, resumed)

async def run_ingestion_pipeline(
    csv_files: Optional[List[str]] = None,
    rss_feeds: Optional[List[str]] = None,
    csv_source_type: str = "local_csv",
    job_id: Optional[str] = None,
) -> dict:
    logger.info(f"Starting background ingestion pipeline (job_id={job_id})")
    try:
        feed_urls = rss_feeds if rss_feeds is not None else (settings.scrapers.get("rss_feeds") or [])
        csv_paths = csv_files if csv_files is not None else (settings.scrapers.get("csv_files") or [])
        seed_entities = settings.ontology.get("seed_entities", [])
        if not (feed_urls or csv_paths) or not seed_entities:
            logger.warning("未設定任何資料來源（rss/csv），略過")
            return {"status": "error", "reason": "missing_sources_or_seed_entities"}

        # 排隊等待：若前一個擷取仍在執行，此 job 會等待其完成
        if _pipeline_lock.locked():
            logger.info("Previous ingestion still running; queuing this job (job_id={})", job_id)
            # status 也要改成 queued：前端依 status 顯示「排隊中」，只改 stage 會一直顯示執行中
            await _report_progress(job_id, status="queued", stage="waiting_for_previous")

        async with _pipeline_lock:
            await _report_progress(job_id, status="running", stage="running")
            return await _run_pipeline_locked(
                feed_urls=feed_urls,
                csv_paths=csv_paths,
                seed_entities=seed_entities,
                csv_source_type=csv_source_type,
                job_id=job_id,
            )

    except Exception as e:
        logger.error(f"Background ingestion pipeline failed (job_id={job_id})", exc_info=True)
        return {"status": "error", "reason": public_failure_reason(e, job_id)}