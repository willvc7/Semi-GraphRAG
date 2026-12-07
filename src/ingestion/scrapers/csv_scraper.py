import csv
import uuid
import os
from datetime import datetime
from typing import List

from src.ingestion.scrapers.base import BaseScraper
from src.ingestion.models import SemiconductorDocument
from src.utils.logger import logger

REQUIRED_CSV_COLUMNS = ["title", "summary", "link", "published_at"]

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
                    fieldnames = [name.strip() for name in (reader.fieldnames or [])]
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
                            title = row.get('title', '').strip()
                            summary = row.get('summary', '').strip()
                            link = row.get('link', '').strip()
                            published_at = row.get('published_at', '').strip()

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

                            try:
                                dt = datetime.strptime(published_at, "%Y/%m/%d")
                            except ValueError:
                                try:
                                    dt = datetime.strptime(published_at, "%Y-%m-%d")
                                except ValueError:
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