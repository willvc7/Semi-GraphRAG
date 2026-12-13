import os
import sys
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware

from src.api.health import router as health_router
from src.api.routes import router
from src.api.security import ENVIRONMENT
from src.utils.logger import CorrelationIdMiddleware, logger
from src.indexer.engine import GraphIndexer

ALLOWED_ORIGINS = os.getenv("CORS_ORIGINS", "http://localhost:3000,http://localhost:8888").split(",")

# logger.add("logs/output.json", serialize=True)

@asynccontextmanager
async def lifespan(app: FastAPI):
    # ==================== Startup 階段 ====================
    logger.info(f"Application starting up in {ENVIRONMENT} mode...")
    try:
        indexer = GraphIndexer()
        await indexer.ensure_initialized()
        logger.info("GraphIndexer initialized successfully (LightRAG/DuckDB connected).")
    except Exception as e:
        logger.critical(f"Failed to initialize GraphIndexer: {e}", exc_info=True)
        logger.critical("Shutting down due to critical initialization failure.")
        sys.exit(1) 
    
    yield   # ← 應用程式正常運行
    
    # ==================== Shutdown 階段 ====================
    logger.info("Application shutting down. Cleaning up resources...")
    from src.services.job_service import job_service, TERMINAL_STATUSES
    unfinished = [r.job_id for r in job_service._jobs.values() if r.status not in TERMINAL_STATUSES]
    if unfinished:
        # 不等它們跑完：下次啟動會標成 interrupted by restart，下次觸發擷取時 resume pass 會接手
        logger.warning(f"關閉時仍有 {len(unfinished)} 個擷取工作未完成，將中斷：{unfinished}")
    try:
        await GraphIndexer().close()
    except Exception as e:
        logger.error(f"Failed to finalize LightRAG storages: {e}", exc_info=True)

# 建立 FastAPI 應用程式
app = FastAPI(
    title="Semi-GraphRAG API",
    description="半導體供應鏈因果圖譜系統 API (Powered by LightRAG)",
    version="1.0.0",
    lifespan=lifespan,
    docs_url="/api/docs" if ENVIRONMENT == "development" else None, # 正式環境隱藏 Swagger UI
    redoc_url=None
)

# --- 中介軟體 (Middleware) 設定 ---
# 1. 請求追蹤
app.add_middleware(CorrelationIdMiddleware)

# 2. Gzip 壓縮 (針對大於 1000 bytes 的圖譜 JSON 回應進行壓縮)
app.add_middleware(GZipMiddleware, minimum_size=1000)

# 3. CORS 安全防護
app.add_middleware(
    CORSMiddleware,
    # 只有明確的 development 才全開；staging 等其他值一律走白名單
    allow_origins=["*"] if ENVIRONMENT == "development" else ALLOWED_ORIGINS,
    # 本服務不使用 cookie；且萬用來源搭配 credentials 是危險組合
    allow_credentials=False,
    allow_methods=["GET", "POST", "PUT", "DELETE", "OPTIONS"],
    allow_headers=["*"],
)

# --- 全域錯誤處理 (Global Exception Handler) ---
@app.exception_handler(Exception)
async def global_exception_handler(request: Request, exc: Exception):
    """攔截所有未預期的錯誤，統一回傳格式，避免敏感資訊外流"""
    logger.error(f"Unhandled Exception on {request.url.path}: {exc}", exc_info=True)
    return JSONResponse(
        status_code=500,
        content={"detail": "伺服器內部發生預期外的錯誤，請聯繫系統管理員。"}
    )

# --- 路由掛載 ---
app.include_router(router, prefix="/api/v1")
app.include_router(health_router)  # /health 不掛版本前綴

# --- 靜態視覺化網頁掛載 ---
static_dir = os.path.join(os.path.dirname(__file__), "static")
os.makedirs(static_dir, exist_ok=True)
app.mount("/graph-view", StaticFiles(directory=static_dir, html=True), name="static")


@app.get("/", include_in_schema=False)
async def root_redirect():
    """直接開 http://localhost:8888 時導向圖譜介面（原本回 404）"""
    return RedirectResponse(url="/graph-view/")


if __name__ == "__main__":
    import uvicorn
    port = int(os.getenv("PORT", 8888))
    uvicorn.run(
        "src.api.main:app", 
        host="0.0.0.0", 
        port=port, 
        reload=(ENVIRONMENT == "development"),
        log_config=None,
        workers=1 # 使用 LightRAG 記憶體消耗較大，本地端建議 workers=1
    )