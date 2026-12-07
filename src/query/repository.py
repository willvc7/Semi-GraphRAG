from abc import ABC, abstractmethod
from typing import List, Dict, Any

class DataRepository(ABC):
    @abstractmethod
    def get_nodes(self) -> List[Dict[str, Any]]:
        pass

    @abstractmethod
    def get_edges(self) -> List[Dict[str, Any]]:
        pass

    @abstractmethod
    def search_entities(self, keyword: str) -> List[Dict[str, Any]]:
        pass