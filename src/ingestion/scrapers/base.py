from abc import ABC, abstractmethod
from typing import List
from src.ingestion.models import SemiconductorDocument

class BaseScraper(ABC):
    @abstractmethod
    def fetch(self) -> List[SemiconductorDocument]:
        """抓取資料並回傳標準化的 Document 列表"""
        pass