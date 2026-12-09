import csv
import uuid
import os
from datetime import datetime
from typing import List, Optional

from src.ingestion.scrapers.base import BaseScraper
from src.ingestion.models import SemiconductorDocument
from src.utils.logger import logger

REQUIRED_CSV_COLUMNS = ["title", "summary", "link", "published_at"]

# fromisoformat 無法解析時的備援格式（斜線日期；strptime 的 %m/%d 也接受單位數月日，如 2026/4/6）
_FALLBACK_DATE_FORMATS = (
    "%Y/%m/%d",
    "%Y/%m/%d %H:%M",
    "%Y/%m/%d %H:%M:%S",
)


def parse_published_at(value: str) -> Optional[datetime]:
    """解析 CSV 的 published_at；無法解析時回傳 None。

    舊版只吃 %Y/%m/%d 與 %Y-%m-%d，`2026-04-16T00:00:00`（processed_docs.jsonl 自己的格式）
    或 `2026-04-16 08:30` 會被整列丟棄，使用者只會在日誌看到 warning。
    fromisoformat（Python 3.11+）涵蓋日期、日期時間、空白或 T 分隔、Z 與時區位移。
    """
    value = value.strip()
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        pass
    for fmt in _FALLBACK_DATE_FORMATS:
        try:
            return datetime.strptime(value, fmt)
        except ValueError:
            continue
    return None

class CsvScraper(BaseScraper):
    def __init__(self, file_paths: List[str], source_type: str = "local_csv"):
        self.file_paths = file_paths
        self.source_type = source_type

    def _skip_row(self, row_idx: int, file_path: str, reason: str):
        logger.warning(
            "CSV row {row_idx} in {file_path} skipped: {reason}",
            row_idx=row_idx,
            file_path=file_path,
            reason=reason
        )

    def fetch(self) -> List[SemiconductorDocument]:
        documents = []
        
        for file_path in self.file_paths:
            if not os.path.exists(file_path):
                logger.error("CSV file not found: {file_path}", file_path=file_path)
                continue
                
            logger.info("Reading local CSV file {file_path}", file_path=file_path)
            
            try:
                with open(file_path, mode='r', encoding='utf-8-sig') as f:
                    reader = csv.DictReader(f)
                    # 標頭常寫成 "title, summary, ..."（逗號後有空格）：檢查與取值必須用同一組去空白的欄名，
                    # 否則檢查會通過、row.get('summary') 卻永遠取不到值，整份檔案被默默丟棄
                    fieldnames = [(name or "").strip() for name in (reader.fieldnames or [])]
                    reader.fieldnames = fieldnames
                    missing = [col for col in REQUIRED_CSV_COLUMNS if col not in fieldnames]
                    if missing:
                        logger.error(
                            "CSV file {file_path} skipped: missing required columns {missing}",
                            file_path=file_path,
                            missing=missing
                        )
                        continue
                    
                    for row_idx, row in enumerate(reader, start=1):
                        try:
                            # 欄位數不足的列，缺的欄位值為 None
                            title = (row.get('title') or '').strip()
                            summary = (row.get('summary') or '').strip()
                            link = (row.get('link') or '').strip()
                            published_at = (row.get('published_at') or '').strip()

                            if not title:
                                self._skip_row(row_idx, file_path, "title 為空")
                                continue

                            if not summary:
                                self._skip_row(row_idx, file_path, "summary 為空")
                                continue

                            if not link:
                                self._skip_row(row_idx, file_path, "source_url (link) 為空")
                                continue

                            if not published_at:
                                self._skip_row(row_idx, file_path, "published_at 為空")
                                continue

                            dt = parse_published_at(published_at)
                            if dt is None:
                                self._skip_row(
                                    row_idx, file_path, f"published_at 格式無法解析: {published_at}"
                                )
                                continue
                            published_at = dt.isoformat()

                            doc = SemiconductorDocument(
                                doc_id=f"csv_{uuid.uuid4().hex[:8]}",
                                source_url=link,
                                source_type=self.source_type,
                                published_at=published_at,
                                content=title + "\n" + summary
                            )
                            documents.append(doc)
                            
                        except Exception as e:
                            logger.warning(
                                "Failed to parse CSV row {row_idx} in {file_path}", 
                                row_idx=row_idx, 
                                file_path=file_path, 
                                error=str(e)
                            )
            except Exception as e:
                logger.error(
                    "Failed to open or read CSV file {file_path}", 
                    file_path=file_path, 
                    error=str(e)
                )
                
        return documents