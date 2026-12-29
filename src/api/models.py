from pydantic import BaseModel, Field
from typing import List, Literal, Optional

# =====================================================================
# Pydantic Models
# =====================================================================

class SearchRequest(BaseModel):
    """
    問答請求
    """
    query: str = Field(
        ..., 
        description="使用者的檢索問題", 
        min_length=1, 
        max_length=500
    )
    # 不開放 bypass：它跳過檢索直接問 LLM，回答不可能帶有可驗證的引用
    mode: Optional[Literal["local", "global", "hybrid", "naive", "mix"]] = Field(
        default=None,
        description="檢索模式 (local / global / hybrid / naive / mix)"
    )
    top_k: Optional[int] = Field(
        default=None,
        ge=1,
        le=200,
        description="檢索的實體／關係數量"
    )
    only_need_context: Optional[bool] = Field(
        default=None, 
        description="只回傳檢索到的上下文，不生成回答，也不做引用驗證"
    )
    # 只影響尚未快取的問題：查詢快取鍵不含溫度，同一題重問會直接回傳快取
    temperature: Optional[float] = Field(
        default=None,
        ge=0,
        le=1,
        description="生成溫度（0–1）；未指定時用 settings.yaml 的 llm.temperature。同一題已有快取時不重新生成"
    )
    response_length: Optional[Literal["short", "bullets", "detailed"]] = Field(
        default=None,
        description="回答長度：short=單段簡答、bullets=條列重點、detailed=多段落（LightRAG 預設）"
    )

class SourceItem(BaseModel):
    citation_id: int
    doc_id: str
    url: str
    title: str

class SearchResponse(BaseModel):
    answer: str
    used_sources: List[SourceItem] = []

class IngestRequest(BaseModel):
    source_type: str = Field(default="rss", description="寫入工作紀錄的標籤，不影響實際擷取的來源")