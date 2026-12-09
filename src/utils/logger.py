# src/utils/logger.py
import logging
import os
import re
import sys
from loguru import logger
from uuid import uuid4
from dotenv import load_dotenv
from fastapi import Request
from starlette.middleware.base import BaseHTTPMiddleware

# 本模組是最早被 import 的專案模組：在此把 .env 載入 os.environ，
# 讓 LOG_LEVEL / APP_ENV / ADMIN_API_TOKEN 等設定不依賴 import 順序（不覆蓋已存在的環境變數）
load_dotenv()

LOG_LEVEL = os.getenv("LOG_LEVEL", "INFO").upper()

# 外部傳入的 X-Correlation-ID 只接受安全字元，避免換行等字元偽造日誌行
_CORRELATION_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")

class InterceptHandler(logging.Handler):
    """攔截標準 logging 並轉交給 loguru"""
    def emit(self, record):
        try:
            level = logger.level(record.levelname).name
        except ValueError:
            level = record.levelno

        frame, depth = logging.currentframe(), 2
        while frame:
            # 取得當前 frame 所在的模組名稱
            module_name = frame.f_globals.get("__name__", "")
            
            # 判斷是否隸屬於標準 logging, loguru 或是這支 logger.py 檔案本身
            is_logging_module = module_name == "logging" or module_name.startswith("logging.")
            is_loguru_module = module_name == "loguru" or module_name.startswith("loguru.")
            is_current_file = frame.f_code.co_filename == __file__

            if is_logging_module or is_loguru_module or is_current_file:
                frame = frame.f_back
                depth += 1
            else:
                break
        logger.opt(depth=depth, exception=record.exc_info).log(
            level, record.getMessage()
        )

# 初始化 Loguru
logger.remove()

def _quota_noise_filter(record):
    """過濾 LightRAG worker 在配額/逾時期間的洗版噪音，保留其他真實錯誤。"""
    message = (record.get("message") or "").lower()
    quota_markers = (
        "429",
        "resource_exhausted",
        "resource exhausted",
        "quota",
        "provider quota",
        "providerquotaerror",
    )
    if "error in decorated function" in message:
        return not any(marker in message for marker in quota_markers)
    if "retrying" in message and any(marker in message for marker in quota_markers):
        return False
    return True

# 請求之外（背景擷取、CLI 腳本）沒有 correlation_id，以 "-" 佔位，format 才不會 KeyError
logger.configure(extra={"correlation_id": "-"})

try:
    logger.add(
        sys.stdout,
        format="<green>{time:YYYY-MM-DD HH:mm:ss.SSS}</green> | <level>{level: <8}</level> | <magenta>{extra[correlation_id]}</magenta> | <cyan>{name}</cyan>:<cyan>{function}</cyan>:<cyan>{line}</cyan> - <level>{message}</level>",
        level=LOG_LEVEL,
        filter=_quota_noise_filter
    )
except ValueError:
    # LOG_LEVEL 打錯字時不要讓整個服務起不來
    logger.add(sys.stdout, level="INFO", filter=_quota_noise_filter)
    logger.warning(f"無效的 LOG_LEVEL={LOG_LEVEL!r}，改用 INFO")

def force_hijack_loggers():
    target_loggers = list(logging.root.manager.loggerDict.keys()) + ["lightrag", "nano-vectordb"]
    
    for name in set(target_loggers):
        l = logging.getLogger(name)
        l.handlers.clear()               # 拆除套件私自安裝的印表機
        l.addHandler(InterceptHandler()) # 強制安裝我們的攔截器
        l.propagate = False              # 禁止往上層傳遞避免重複列印

# 開機先掃蕩一次
force_hijack_loggers()

class CorrelationIdMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        incoming = request.headers.get("X-Correlation-ID", "")
        correlation_id = incoming if _CORRELATION_ID_RE.match(incoming) else uuid4().hex
        with logger.contextualize(correlation_id=correlation_id):
            response = await call_next(request)
            response.headers["X-Correlation-ID"] = correlation_id
            return response
