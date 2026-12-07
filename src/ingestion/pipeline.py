import os
import threading
from typing import List
from src.ingestion.models import SemiconductorDocument
from src.ingestion.jsonl_repair import parse_line_fragments, repair_jsonl_file
from src.utils.logger import logger

# 序列化對 processed_docs.jsonl / seen_urls.txt 的寫入，防止併發 append 造成黏行
_jsonl_write_lock = threading.Lock()

class ETLPipeline:
    def __init__(self, seed_entities: List[str], output_dir: str = "data/processed"):
        self.seed_entities = [entity.lower() for entity in seed_entities]
        self.output_dir = output_dir
        self.history_file = os.path.join(output_dir, "seen_urls.txt")
        self.jsonl_file = os.path.join(output_dir, "processed_docs.jsonl")
        os.makedirs(self.output_dir, exist_ok=True)
        self.seen_urls = self._load_seen_urls()
        self.jsonl_urls = self._load_jsonl_urls()

    def _load_seen_urls(self) -> set:
        """載入已提交給 LightRAG 並成功的 URL 歷史紀錄"""
        if not os.path.exists(self.history_file):
            return set()
        with open(self.history_file, 'r', encoding='utf-8') as f:
            return set(line.strip() for line in f)

    def _load_jsonl_urls(self) -> set:
        """載入已存在於 processed_docs.jsonl 的 URL，避免重複寫入"""
        if not os.path.exists(self.jsonl_file):
            return set()
        urls = set()
        try:
            with open(self.jsonl_file, 'r', encoding='utf-8') as f:
                for line in f:
                    if not line.strip():
                        continue
                    docs, _repaired = parse_line_fragments(line)
                    if not docs:
                        continue
                    for d in docs:
                        urls.add((d.get("source_url") or "").strip())
        except Exception as e:
            logger.warning("Failed to read existing processed_docs.jsonl: {e}", e=str(e))
        return urls

    def _save_seen_urls(self, new_urls: List[str]):
        """將已成功提交的 URL 寫入歷史紀錄"""
        if not new_urls: return
        with _jsonl_write_lock:
            with open(self.history_file, 'a', encoding='utf-8') as f:
                for url in new_urls:
                    f.write(f"{url}\n")
                    self.seen_urls.add(url)

    def _co_occurrence_filter(self, content: str) -> List[str]:
        """檢查文章是否包含至少 2 個種子實體，並回傳命中的實體"""
        content_lower = content.lower()
        hits = [entity for entity in self.seed_entities if entity in content_lower]
        return hits

    def process(self, documents: List[SemiconductorDocument]):
        """純過濾：去重 + 共現過濾。不寫任何持久化狀態。

        寫入（processed_docs.jsonl / seen_urls.txt）交由 commit() 在
        LightRAG 提交成功後才執行，確保 checkpoint 不會早於實際索引。
        """
        valid_docs = []

        for doc in documents:
            if doc.source_url in self.seen_urls:
                logger.debug(f"Skipping duplicate URL: {doc.source_url}")
                continue

            hits = self._co_occurrence_filter(doc.content)

            if len(hits) >= 2:
                doc.entities_detected = hits
                valid_docs.append(doc)
            else:
                logger.debug("Document rejected by filter", url=doc.source_url)

        logger.info("ETL filtering completed", processed=len(documents), valid=len(valid_docs))
        return valid_docs

    def commit(self, valid_docs: List[SemiconductorDocument]):
        """LightRAG 提交成功後才呼叫：寫入 JSONL 與 seen_urls。

        兩者皆以 URL 去重（冪等），即使先前某次執行在 LightRAG 端回滾、
        或同批文件被重複跑，也只會寫入一次。
        """
        new_docs = [doc for doc in valid_docs if doc.source_url not in self.seen_urls]
        if not new_docs:
            return
        self._save_to_jsonl(new_docs)
        self._save_seen_urls([doc.source_url for doc in new_docs])

    def _ensure_trailing_newline(self, file_path: str):
        """若檔案存在且最後一筆資料未以換行結尾，先補上換行，避免下次 append 黏行"""
        if not os.path.exists(file_path) or os.path.getsize(file_path) == 0:
            return
        with open(file_path, 'rb') as f:
            f.seek(-1, os.SEEK_END)
            last = f.read(1)
        if last != b"\n":
            with open(file_path, 'ab') as f:
                f.write(b"\n")

    def _save_to_jsonl(self, documents: List[SemiconductorDocument]):
        if not documents:
            return
        new_entries = [doc for doc in documents if doc.source_url not in self.jsonl_urls]
        if not new_entries:
            return
        with _jsonl_write_lock:
            self._ensure_trailing_newline(self.jsonl_file)
            with open(self.jsonl_file, 'a', encoding='utf-8', newline='\n') as f:
                for doc in new_entries:
                    f.write(doc.model_dump_json() + '\n')
                    self.jsonl_urls.add(doc.source_url)
        # 寫後驗證：若檔案出現黏行/畸形行/CRLF 混用，立即修復
        try:
            summary = repair_jsonl_file(self.jsonl_file)
            if summary.get("changed"):
                logger.warning(
                    "processed_docs.jsonl 發現並已修復問題：{before}",
                    before=summary.get("before"),
                )
        except Exception as e:
            logger.warning("processed_docs.jsonl 寫後驗證失敗: {e}", e=str(e))