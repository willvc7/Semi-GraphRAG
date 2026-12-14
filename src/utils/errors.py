"""把內部錯誤轉成可以回給使用者的訊息。

原則：原始例外字串（可能含檔案路徑、SQL、內部主機名）只寫進伺服器日誌；
回給前端的只有「使用者能據以行動」的原因，或一個可以拿去對日誌的識別碼。
"""
import re
from typing import Optional

GENERIC_LLM_FAILURE = "LLM 服務暫時無法回應（可能是模型過載、配額用盡或模型名稱無效），請查看伺服器日誌後再試。"

# 引用驗證全部失敗（拒答）的訊息開頭；eval_search 靠它分辨「拒答」與「服務錯誤」，改字兩邊一起生效
REFUSAL_DETAIL = "無法產生具備有效參考來源的回答"


def classify_service_failure(message: str) -> Optional[str]:
    """辨識嵌入 / LLM 服務的已知失敗原因；認不出來時回傳 None。

    LightRAG 只給錯誤字串，所以靠關鍵字與狀態碼判斷。狀態碼用字界比對，避免 "1503 ms" 被當成 503。
    """
    text = (message or "").lower()
    if "ollama" in text:
        return "無法連線到 Ollama 服務（嵌入模型在本機執行），請確認 Ollama 已啟動且已下載所需模型後再試。"
    if re.search(r"\b429\b", text) or "resource_exhausted" in text or "quota" in text:
        return "LLM 配額已用盡，請稍後或隔天再試。"
    if re.search(r"\b503\b", text) or "unavailable" in text or "overloaded" in text:
        return "LLM 服務目前過載，請稍後再試。"
    if re.search(r"\b404\b", text) or "not_found" in text:
        return "找不到設定的 LLM 模型，請檢查 settings.yaml 的模型名稱。"
    return None


def describe_service_failure(message: str) -> str:
    """查詢失敗時回給使用者的訊息：認得的原因照實說，否則給通用的 LLM 失敗提示。"""
    return classify_service_failure(message) or GENERIC_LLM_FAILURE


def public_failure_reason(exc: BaseException, job_id: Optional[str] = None) -> str:
    """背景工作失敗時存進 job 紀錄、會被 GET /ingest/jobs 公開回傳的原因。

    舊版直接存 str(e)，而查詢 job 狀態不需驗證，任何人都看得到內部例外細節。
    """
    known = classify_service_failure(str(exc))
    if known:
        return known
    ref = f"job_id={job_id}" if job_id else "時間點"
    return f"擷取失敗（{type(exc).__name__}），詳細原因請以 {ref} 查看伺服器日誌。"