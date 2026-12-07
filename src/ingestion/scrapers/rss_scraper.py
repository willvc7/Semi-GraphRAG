import calendar
import feedparser
import uuid
from datetime import datetime, timezone
from typing import List
from src.ingestion.scrapers.base import BaseScraper
from src.ingestion.models import SemiconductorDocument
from src.utils.logger import logger

class RssScraper(BaseScraper):
    def __init__(self, feed_urls: List[str]):
        self.feed_urls = feed_urls

    @staticmethod
    def _parse_published_at(entry) -> datetime:
        """解析 RSS 發布時間（UTC）；解析不到才回退為抓取當下（UTC）"""
        published_parsed = getattr(entry, "published_parsed", None)
        if published_parsed:
            try:
                return datetime.fromtimestamp(
                    calendar.timegm(published_parsed), tz=timezone.utc
                ).replace(tzinfo=None)
            except Exception:
                pass
        return datetime.now(timezone.utc).replace(tzinfo=None)

    def fetch(self) -> List[SemiconductorDocument]:
        documents = []
        for url in self.feed_urls:
            try:
                logger.info("Fetching RSS feed {url}", url=url)
                feed = feedparser.parse(url)
            except Exception as e:
                logger.error("Failed to fetch RSS feed {url}: {e}", url=url, e=str(e))
                continue

            for entry in feed.entries:
                try:
                    link = (entry.link or "").strip()
                    if not link:
                        logger.warning(
                            "Skipping RSS entry without a valid link in feed {url}", url=url
                        )
                        continue

                    doc = SemiconductorDocument(
                        doc_id=f"rss_{uuid.uuid4().hex[:8]}",
                        source_url=link,
                        source_type="rss_news",
                        published_at=self._parse_published_at(entry),
                        content=entry.title + "\n" + entry.get('summary', '')
                    )
                    documents.append(doc)
                except Exception as e:
                    logger.warning("Failed to parse RSS entry", error=str(e))
        return documents