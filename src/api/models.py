from pydantic import BaseModel, Field
from typing import List, Optional

# =====================================================================
# Pydantic Models
# =====================================================================

class SearchRequest(BaseModel):
    """
    搜索 API 的請求模型
    """
    query: str = Field(
        ..., 
        description="使用者的檢索問題", 
        min_length=1, 
        max_length=500
    )
    mode: Optional[str] = Field(
        default=None, 
        description="檢索模式 (e.g., 'local', 'global', 'hybrid')"
    )
    top_k: Optional[int] = Field(
        default=None, 
        description="檢索返回的 Top-K 區塊數量"
    )
    only_need_context: Optional[bool] = Field(
        default=None, 
        description="是否僅返回上下文，不調用 LLM 生成回答"
    )

class SourceItem(BaseModel):
    citation_id: int
    doc_id: str
    url: str
    title: str

class SearchResponse(BaseModel):
    answer: str
    used_sources: List[SourceItem] = []
    retrieved_but_unused: List[SourceItem] = []

class IngestRequest(BaseModel):
    source_type: str = Field(default="rss")