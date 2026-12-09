import os
import asyncio
from typing import Dict, Optional, Set
from src.utils.logger import logger
from src.ingestion.jsonl_repair import parse_line_fragments

class DocumentRepository:
    """處理本地 JSONL 文件資料庫的存取，並快取至記憶體以支援 O(1) / 高效搜尋"""

    def __init__(self, file_path: str):
        self.file_path = file_path
        self._cache: Dict[str, Dict[str, str]] = {}
        self._is_loaded = False
        self._loaded_mtime: Optional[float] = None
        self._lock = asyncio.Lock()  # 防止高併發時重複加載

    @staticmethod
    def _file_mtime(path: str) -> Optional[float]:
        try:
            return os.path.getmtime(path)
        except OSError:
            return None

    async def _load_data_if_needed(self):
        current_mtime = self._file_mtime(self.file_path)
        if self._is_loaded and current_mtime is not None and current_mtime == self._loaded_mtime:
            return
        async with self._lock:
            if self._is_loaded and current_mtime is not None and current_mtime == self._loaded_mtime:
                return
            if current_mtime is None:
                logger.warning(f"找不到本地文件資料庫檔案: {self.file_path}")
                return
            try:
                def read_file():
                    cache = {}
                    with open(self.file_path, "r", encoding="utf-8") as f:
                        for line in f:
                            if not line.strip():
                                continue
                            docs, repaired = parse_line_fragments(line)
                            if not docs:
                                logger.warning(f"跳過畸形 JSONL 行: {line.strip()[:60]!r}")
                                continue
                            if repaired:
                                logger.warning(f"偵測到黏行並自動拆解為 {len(docs)} 筆文件")
                            for doc in docs:
                                news_url = doc.get("source_url", "")
                                content = doc.get("content", "")
                                if not news_url or not content:
                                    continue

                                cache[news_url] = {
                                    "url": news_url,
                                    "title": title_from_content(content),
                                }
                    return cache
                # 將耗時的磁碟 I/O 操作放入 ThreadPool 執行，避免阻塞 Event Loop
                self._cache = await asyncio.to_thread(read_file)
                self._loaded_mtime = current_mtime
                self._is_loaded = True
                logger.info(f"成功載入 {len(self._cache)} 筆文件資料至記憶體。")
            except Exception as e:
                logger.warning(f"讀取來源文件尋找 URL 失敗: {e}")

    async def document_count(self) -> int:
        """目前可供引用驗證的文件數（檔案不存在或為空時為 0）"""
        await self._load_data_if_needed()
        if self._file_mtime(self.file_path) is None:
            return 0
        return len(self._cache)

    async def find_urls_by_titles(self, titles_to_find: Set[str]) -> Dict[str, Dict[str, str]]:
        """以 References 區塊中的 URL 精確比對記憶體快取，回傳對應的文獻資訊"""
        await self._load_data_if_needed()
        matched_results = {}

        for target in titles_to_find:
            if not target.strip():
                continue

            if target in self._cache:
                matched_results[target] = self._cache[target]
                continue
        return matched_results

TITLE_MAX_CHARS = 60


def title_from_content(content: str) -> str:
    """文件標題 = 內文第一行。

    JSONL 沒有獨立的 title 欄位：RSS 與 CSV 擷取都把內文存成「標題 + 換行 + 摘要」。
    舊版取內文前 40 字，標題較短時會把換行和摘要開頭一起帶進參考文獻（「…項目⏎隨著…」）。
    """
    first_line = content.strip().split("\n", 1)[0].strip()
    if len(first_line) > TITLE_MAX_CHARS:
        return first_line[:TITLE_MAX_CHARS] + "…"
    return first_line


# =====================================================================
# Singleton Instance & Dependency Injection
# =====================================================================
JSONL_PATH = os.getenv("PROCESSED_DOCS_PATH", "data/processed/processed_docs.jsonl")
document_repository_instance = DocumentRepository(JSONL_PATH)

def get_document_repository() -> DocumentRepository:
    return document_repository_instance