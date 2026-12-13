import csv
import io
import os
import uuid
from datetime import datetime

from fastapi import APIRouter, Depends, UploadFile, File, HTTPException

from src.api.security import require_admin
from src.tasks.ingest import run_ingestion_pipeline
from src.services.job_service import job_service
from src.ingestion.scrapers.csv_scraper import REQUIRED_CSV_COLUMNS
from src.config.settings import settings
from src.utils.logger import logger

router = APIRouter(prefix="/ingest", tags=["Ingest"])

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
UPLOAD_DIR = os.path.join(REPO_ROOT, "data", "uploads")
MAX_UPLOAD_SIZE = 5 * 1024 * 1024  # 5 MB
DANGEROUS_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


def _sanitize_cell(value: str) -> str:
    """CSV injection 防護：儲存前對以 =、+、-、@ 開頭的欄位加上 ' 前綴"""
    if value.startswith(DANGEROUS_PREFIXES):
        return "'" + value
    return value


def _validate_and_save_csv(filename: str, raw: bytes) -> str:
    if not filename or not os.path.basename(filename).lower().endswith(".csv"):
        raise HTTPException(status_code=400, detail="僅接受 .csv 檔案")

    if not raw:
        raise HTTPException(status_code=400, detail="上傳的檔案為空")
    if len(raw) > MAX_UPLOAD_SIZE:
        raise HTTPException(status_code=400, detail="檔案大小不可超過 5 MB")

    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise HTTPException(status_code=400, detail="僅接受 UTF-8 編碼的 CSV 檔案（可含 BOM）")

    reader = csv.DictReader(io.StringIO(text))
    # 以去空白後的欄名寫回，讀取端（CsvScraper）才能用 'summary' 等名稱取到值
    fieldnames = [(name or "").strip() for name in (reader.fieldnames or [])]
    reader.fieldnames = fieldnames
    missing = [col for col in REQUIRED_CSV_COLUMNS if col not in fieldnames]
    if missing:
        raise HTTPException(
            status_code=400,
            detail=f"CSV 缺少必要欄位: {', '.join(missing)}（必要: {', '.join(REQUIRED_CSV_COLUMNS)}）"
        )

    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(fieldnames)
    for row in reader:
        writer.writerow([_sanitize_cell(row.get(col) or "") for col in fieldnames])

    os.makedirs(UPLOAD_DIR, exist_ok=True)
    save_path = os.path.join(
        UPLOAD_DIR,
        f"{datetime.now().strftime('%Y%m%d-%H%M%S')}_{uuid.uuid4().hex[:6]}.csv",
    )
    with open(save_path, "w", encoding="utf-8-sig", newline="") as f:
        f.write(buffer.getvalue())

    logger.info("Saved uploaded CSV to {path}", path=save_path)
    return save_path


@router.post("/upload", dependencies=[Depends(require_admin)])
async def upload_csv(file: UploadFile = File(...)):
    # 快速失敗：若目前沒有 seed entities，共現過濾必然無法執行。
    # 必須在存檔前檢查，否則每次失敗都在 data/uploads/ 留下孤兒檔。
    seed_entities = settings.ontology.get("seed_entities", [])
    if not seed_entities:
        raise HTTPException(status_code=400, detail="目前沒有 seed entities，無法執行共現過濾")

    # 最多讀到上限 + 1 byte 就足以判斷超過大小；舊版整檔讀進記憶體後才檢查
    raw = await file.read(MAX_UPLOAD_SIZE + 1)
    save_path = _validate_and_save_csv(file.filename or "", raw)

    async def _run(job_id: str) -> dict:
        return await run_ingestion_pipeline(
            csv_files=[save_path],
            rss_feeds=[],
            csv_source_type="user_upload",
            job_id=job_id,
        )

    job_id = await job_service.submit("upload", _run)
    return {
        "status": "success",
        "message": "CSV 已上傳，擷取已排入背景執行。",
        "job_id": job_id,
    }
