from pydantic import BaseModel, Field, field_validator
from typing import List
from datetime import datetime

class SemiconductorDocument(BaseModel):
    doc_id: str
    source_url: str
    source_type: str = Field(..., description="例如: news, sec_filing, rss")
    published_at: datetime
    content: str
    entities_detected: List[str] = Field(default_factory=list)

    @field_validator('content')
    @classmethod
    def content_must_not_be_empty(cls, v: str) -> str:
        if not v or len(v.strip()) < 10:
            raise ValueError("文章內容過短或為空")
        return v

    @field_validator('source_url')
    @classmethod
    def source_url_must_not_be_empty(cls, v: str) -> str:
        if not v or not v.strip():
            raise ValueError("來源網址不可為空")
        return v.strip()