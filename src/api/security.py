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


async def require_admin(x_admin_token: Optional[str] = Header(default=None)) -> None:
    if ADMIN_API_TOKEN is None:
        if is_development():
            return
        raise HTTPException(
            status_code=403,
            detail="伺服器未設定 ADMIN_API_TOKEN，管理操作已停用。",
        )
    if not x_admin_token or not secrets.compare_digest(x_admin_token, ADMIN_API_TOKEN):
        raise HTTPException(status_code=401, detail="需要有效的管理權杖（X-Admin-Token）。")
