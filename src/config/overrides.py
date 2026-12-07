"""管理中心的 runtime 設定覆寫持久層。

管理中心（admin 頁面）對「資料來源」與「seed 實體」的修改不會直接寫入
settings.yaml（主設定檔），而是寫入 data/admin_overrides.json（gitignored）。
載入時由 apply_overrides_to_settings() 合併進記憶體中的 settings 單例，
因此 /ingest/sources 與 run_ingestion_pipeline 無需修改即可讀到最新值。
"""
import json
import os
from typing import List, Optional

import yaml

from src.utils.logger import logger

OVERRIDES_PATH = os.path.join("data", "admin_overrides.json")

# 欄位 None = 沿用 settings.yaml 的值
DEFAULT_OVERRIDES = {
    "rss_feeds": None,
    "csv_files": None,
    "seed_entities_extra": [],
}


class AdminOverrides:
    def __init__(self, path: str = OVERRIDES_PATH):
        self.path = path
        self.data = self._load()

    def _load(self) -> dict:
        data = {}
        if os.path.exists(self.path):
            try:
                with open(self.path, "r", encoding="utf-8") as f:
                    data = json.load(f)
            except Exception as e:
                logger.error(f"Failed to load admin overrides from {self.path}: {e}")
                data = {}
        merged = dict(DEFAULT_OVERRIDES)
        merged.update(data or {})
        merged["rss_feeds"] = merged.get("rss_feeds") or None
        merged["csv_files"] = merged.get("csv_files") or None
        merged["seed_entities_extra"] = merged.get("seed_entities_extra") or []
        return merged

    def save(self) -> None:
        os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
        with open(self.path, "w", encoding="utf-8") as f:
            json.dump(self.data, f, ensure_ascii=False, indent=2)

    # --- 存取子 ---
    @property
    def rss_feeds(self) -> Optional[List[str]]:
        return self.data.get("rss_feeds")

    @property
    def csv_files(self) -> Optional[List[str]]:
        return self.data.get("csv_files")

    @property
    def seed_entities_extra(self) -> List[str]:
        return self.data.get("seed_entities_extra") or []

    def set_sources(self, rss_feeds: Optional[List[str]], csv_files: Optional[List[str]]) -> None:
        """傳入 None 代表不變更；傳入 [] 代表清空（回到 settings.yaml 需用 reset_sources）。"""
        if rss_feeds is not None:
            self.data["rss_feeds"] = rss_feeds
        if csv_files is not None:
            self.data["csv_files"] = csv_files
        self.save()

    def reset_sources(self) -> None:
        self.data["rss_feeds"] = None
        self.data["csv_files"] = None
        self.save()

    def set_seed_entities_extra(self, seeds: List[str]) -> None:
        self.data["seed_entities_extra"] = seeds
        self.save()


def _load_base_scrapers() -> dict:
    """讀取 settings.yaml 的原始來源設定（未經任何覆寫）。"""
    try:
        with open("settings.yaml", "r", encoding="utf-8") as f:
            data = yaml.safe_load(f) or {}
        return data.get("scrapers") or {}
    except Exception as e:
        logger.error(f"Failed to read settings.yaml base scrapers: {e}")
        return {}


def apply_overrides_to_settings(settings) -> None:
    """將 overrides 合併進記憶體中的 settings 單例。

    覆寫值為 None 時，還原為 settings.yaml 的基底值。
    需在 settings.py 載入後、以及每次 PUT /admin/config 後呼叫。
    """
    overrides = AdminOverrides()
    base = _load_base_scrapers()

    scrapers = settings.scrapers
    scrapers["rss_feeds"] = overrides.rss_feeds if overrides.rss_feeds is not None else (base.get("rss_feeds") or [])
    scrapers["csv_files"] = overrides.csv_files if overrides.csv_files is not None else (base.get("csv_files") or [])

    extra = overrides.seed_entities_extra
    if extra:
        existing = settings.ontology.get("seed_entities", [])
        settings.ontology["seed_entities"] = sorted(set(existing + extra))

    logger.debug(
        "Applied admin overrides to settings",
        rss_feeds=scrapers.get("rss_feeds"),
        csv_files=scrapers.get("csv_files"),
        seed_count=len(settings.ontology.get("seed_entities", [])),
    )