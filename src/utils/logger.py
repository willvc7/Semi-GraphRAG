# src/utils/logger.py
import logging
import sys
from loguru import logger
from uuid import uuid4
from fastapi import Request
from starlette.middleware.base import BaseHTTPMiddleware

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

logger.add(
    sys.stdout, 
    format="<green>{time:YYYY-MM-DD HH:mm:ss.SSS}</green> | <level>{level: <8}</level> | <cyan>{name}</cyan>:<cyan>{function}</cyan>:<cyan>{line}</cyan> - <level>{message}</level>",
    level="INFO",
    filter=_quota_noise_filter
)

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
        correlation_id = request.headers.get("X-Correlation-ID", str(uuid4()))
        with logger.contextualize(correlation_id=correlation_id):
            response = await call_next(request)
            response.headers["X-Correlation-ID"] = correlation_id
            return response
