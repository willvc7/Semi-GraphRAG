import os
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware

from src.api.health import router as health_router
from src.api.routes import router
from src.api.security import ENVIRONMENT, bind_host
from src.utils.logger import CorrelationIdMiddleware, logger
from src.indexer.engine import GraphIndexer

# 逗號後常帶空白（"a, b"）：不 strip 的話 " b" 永遠比對不到 Origin 標頭
ALLOWED_ORIGINS = [
    o.strip()
    for o in os.getenv("CORS_ORIGINS", "http://localhost:3000,http://localhost:8888").split(",")
    if o.strip()
]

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
        # 交給 uvicorn 處理：它會記錄 "Application startup failed" 並以非零碼結束；
        # sys.exit 在 lifespan 裡是 BaseException，會繞過 TestClient 等呼叫端的一般例外處理
        raise
    
    yield
    
    # ==================== Shutdown 階段 ====================
    logger.info("Application shutting down. Cleaning up resources...")
    from src.services.job_service import job_service, TERMINAL_STATUSES
    unfinished = [r.job_id for r in job_service._jobs.values() if r.status not in TERMINAL_STATUSES]
    if unfinished:
        logger.warning(f"關閉時仍有 {len(unfinished)} 個擷取工作未完成，將中斷：{unfinished}")
    try:
        await GraphIndexer().close()
    except Exception as e:
        logger.error(f"Failed to finalize LightRAG storages: {e}", exc_info=True)

# 與 pyproject.toml 的 version 一致（專案本身不安裝成套件，無法用 importlib.metadata 讀取；測試會比對）
API_VERSION = "0.1.0"

# Swagger 的分類與顯示順序
OPENAPI_TAGS = [
    {"name": "問答", "description": "以圖譜檢索生成回答，並驗證每個引用的來源"},
    {"name": "圖譜", "description": "匯出圖譜，以及檢視、編輯、合併、刪除實體"},
    {"name": "擷取", "description": "上傳或觸發新聞擷取，查詢背景工作狀態"},
    {"name": "管理", "description": "資料來源、seed 實體與產業本體"},
    {"name": "系統", "description": "服務狀態"},
]


def docs_urls(environment: str) -> dict:
    """只有開發模式提供 Swagger UI 與 OpenAPI 規格檔，其他環境兩者都關閉。"""
    enabled = environment == "development"
    return {
        "docs_url": "/api/docs" if enabled else None,
        "openapi_url": "/openapi.json" if enabled else None,
        "redoc_url": None,
    }


# 建立 FastAPI 應用程式
app = FastAPI(
    title="Semi-GraphRAG API",
    description="半導體供應鏈因果知識圖譜 RAG 系統。會修改資料的端點需在 `X-Admin-Token` 標頭帶入管理權杖。",
    version=API_VERSION,
    openapi_tags=OPENAPI_TAGS,
    lifespan=lifespan,
    **docs_urls(ENVIRONMENT),
)

# --- 中介軟體 (Middleware) 設定 ---
# 1. 請求追蹤
app.add_middleware(CorrelationIdMiddleware)

# 2. Gzip 壓縮 (針對大於 1000 bytes 的圖譜 JSON 回應進行壓縮)
app.add_middleware(GZipMiddleware, minimum_size=1000)

# 3. CORS 安全防護
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"] if ENVIRONMENT == "development" else ALLOWED_ORIGINS,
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
app.include_router(health_router)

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
        host=bind_host(),
        port=port, 
        reload=(ENVIRONMENT == "development"),
        log_config=None,
        workers=1 # 使用 LightRAG 記憶體消耗較大，本地端建議 workers=1
    )