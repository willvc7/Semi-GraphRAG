"""管理操作的存取控制。

會修改圖譜、設定或觸發擷取（耗用 LLM 配額）的端點都掛上 require_admin：
- 設定了 ADMIN_API_TOKEN：請求必須帶 `X-Admin-Token` 標頭且相符（以定時比較避免時序攻擊）。
- 未設定且 APP_ENV=development：放行，維持本機開發的便利。
- 未設定且非 development：一律拒絕。預設採安全設定，忘了設 token 時不會變成任何人都能刪圖譜。

唯讀端點（查詢、圖譜匯出、job 狀態）不受影響。
"""
import os
import secrets
from typing import Optional

from fastapi import Header, HTTPException

import src.utils.logger  # noqa: F401  確保 .env 已載入 os.environ

# 未設定時視為正式環境：Swagger 隱藏、CORS 只允許白名單、管理端點需要 token
ENVIRONMENT = os.getenv("APP_ENV", "production")
ADMIN_API_TOKEN = os.getenv("ADMIN_API_TOKEN") or None


def is_development() -> bool:
    return ENVIRONMENT == "development"


def bind_host() -> str:
    """服務監聽的位址；API_HOST 優先。

    開發模式未設權杖時管理端點免驗證，所以預設只允許本機連線，避免同一網路的其他人修改圖譜。
    容器內必須監聽所有介面才能從外部連入，由 Dockerfile 設定 API_HOST。
    """
    return os.getenv("API_HOST") or ("127.0.0.1" if is_development() else "0.0.0.0")


# Swagger 用：掛 require_admin 的端點可能回傳的錯誤
ADMIN_RESPONSES = {
    401: {"description": "缺少管理權杖或權杖不正確"},
    403: {"description": "伺服器未設定 ADMIN_API_TOKEN，管理操作已停用"},
}


async def require_admin(x_admin_token: Optional[str] = Header(default=None)) -> None:
    if ADMIN_API_TOKEN is None:
        if is_development():
            return
        raise HTTPException(
            status_code=403,
            detail="伺服器未設定 ADMIN_API_TOKEN，管理操作已停用。",
        )
    # 比對 bytes：compare_digest 遇到含非 ASCII 的 str 會丟 TypeError（變成 500 而不是 401）。
    # Starlette 以 latin-1 解碼標頭，encode("latin-1") 可還原用戶端送來的原始位元組；
    # 權杖本身以 UTF-8 編碼，因此用戶端以 UTF-8 送出的非 ASCII 權杖也能正確比對。
    if not x_admin_token or not secrets.compare_digest(
        x_admin_token.encode("latin-1", errors="replace"), ADMIN_API_TOKEN.encode("utf-8")
    ):
        raise HTTPException(status_code=401, detail="需要有效的管理權杖（X-Admin-Token）。")