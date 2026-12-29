"""管理中心 (Admin) API。

提供資料來源設定、seed 實體管理與 ontology 重載，供 /graph-view/admin.html 使用。
runtime 修改一律寫入 data/admin_overrides.json（不直接改 settings.yaml），
並同步更新記憶體中的 settings 單例，使下一次擷取立即生效。
"""
import os
from typing import List, Optional

import yaml
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from src.api.security import ADMIN_RESPONSES, require_admin
from src.config.overrides import AdminOverrides, apply_overrides_to_settings
from src.config.settings import settings
from src.ingestion.ontology_loader import OntologyLoader, resolve_ontology_path
from src.utils.logger import logger

router = APIRouter(prefix="/admin", tags=["管理"])

class AdminConfigUpdate(BaseModel):
    enabled_rss_feeds: Optional[List[str]] = None
    csv_files: Optional[List[str]] = None
    seed_entities_extra: Optional[List[str]] = None
    reset_sources: bool = False


def _base_yaml_config() -> dict:
    """直接讀取 settings.yaml 的原始設定（未經 overrides/DB 合併）。"""
    try:
        with open("settings.yaml", "r", encoding="utf-8") as f:
            data = yaml.safe_load(f) or {}
        return data
    except Exception as e:
        logger.error(f"Failed to read settings.yaml for admin config: {e}")
        return {}


def _db_entity_names() -> List[str]:
    if not os.path.exists(settings.DB_PATH):
        return []
    try:
        from src.query.duckdb_impl import DuckDBRepository
        with DuckDBRepository() as repo:
            return [n["name"] for n in repo.get_nodes() if n.get("name")]
    except Exception as e:
        logger.warning(f"Failed to read DuckDB entities for admin config: {e}")
        return []


def _ontology_stats() -> dict:
    stats = {"companies": 0, "categories": 0, "other": 0, "total": 0}
    if not os.path.exists(settings.DB_PATH):
        return stats
    try:
        from src.query.duckdb_impl import DuckDBRepository
        with DuckDBRepository() as repo:
            rows = repo.conn.execute(
                "SELECT entity_type, COUNT(*) AS cnt FROM Entities GROUP BY entity_type"
            ).fetchall()
        for et, cnt in rows:
            key = "companies" if et == "company" else ("categories" if et == "category" else "other")
            stats[key] = int(cnt)
            stats["total"] += int(cnt)
        return stats
    except Exception as e:
        logger.warning(f"Failed to read ontology stats: {e}")
        return stats


def _build_config_payload() -> dict:
    overrides = AdminOverrides()
    base = _base_yaml_config()
    base_scrapers = base.get("scrapers") or {}
    base_seeds = base.get("ontology", {}).get("seed_entities") or []

    base_rss = base_scrapers.get("rss_feeds") or []
    base_csv = base_scrapers.get("csv_files") or []
    catalog = base_scrapers.get("rss_feed_catalog") or []

    eff_rss = overrides.rss_feeds if overrides.rss_feeds is not None else base_rss
    eff_csv = overrides.csv_files if overrides.csv_files is not None else base_csv
    eff_rss_set = set(eff_rss)

    # 支援來源目錄（勾選式），並附上 enabled 旗標
    feed_catalog = [
        {
            "name": (item.get("name") or item.get("url") or ""),
            "url": item.get("url", ""),
            "enabled": item.get("url") in eff_rss_set,
        }
        for item in catalog
        if item.get("url")
    ]
    # yaml 已啟用但不在目錄中的舊來源（保留顯示，標記為自訂，避免資料遺失）
    catalog_urls = {item.get("url") for item in catalog if item.get("url")}
    custom_rss = [u for u in eff_rss if u not in catalog_urls]

    extra_seeds = overrides.seed_entities_extra
    db_seeds = _db_entity_names()
    effective_seeds = sorted(set(list(base_seeds) + list(extra_seeds) + list(db_seeds)))

    return {
        "feed_catalog": feed_catalog,
        "custom_rss_feeds": custom_rss,
        "sources": {
            "rss_feeds": eff_rss,
            "csv_files": eff_csv,
        },
        "sources_overrides": {
            "rss_feeds": overrides.rss_feeds,
            "csv_files": overrides.csv_files,
        },
        "seeds": {
            "yaml": base_seeds,
            "extra": extra_seeds,
            "db": db_seeds,
            "effective": effective_seeds,
        },
        "ontology_stats": _ontology_stats(),
    }


@router.get("/config", summary="取得來源、seed 實體與本體統計")
def get_admin_config():
    """回傳目前有效的來源設定、seed 實體（含來源分類）與 ontology 統計。"""
    return _build_config_payload()


@router.put("/config", summary="更新來源與自訂 seed 實體", dependencies=[Depends(require_admin)], responses=ADMIN_RESPONSES)
def update_admin_config(request: AdminConfigUpdate):
    """寫入 data/admin_overrides.json 並立即生效，不修改 settings.yaml。"""
    overrides = AdminOverrides()

    if request.reset_sources:
        overrides.reset_sources()
    elif request.enabled_rss_feeds is not None:
        # 勾選式來源管理：將勾選的 RSS URL 清單寫入覆寫
        overrides.set_sources(rss_feeds=request.enabled_rss_feeds, csv_files=request.csv_files)
    elif request.csv_files is not None:
        overrides.set_sources(rss_feeds=None, csv_files=request.csv_files)

    if request.seed_entities_extra is not None:
        overrides.set_seed_entities_extra(request.seed_entities_extra)

    apply_overrides_to_settings(settings)
    logger.info(
        "Admin config updated",
        enabled_rss_feeds=request.enabled_rss_feeds,
        csv_files=request.csv_files,
        seed_entities_extra=request.seed_entities_extra,
        reset_sources=request.reset_sources,
    )
    return {"status": "success", "data": _build_config_payload()}


@router.post("/ontology/reload", summary="重新載入產業本體", dependencies=[Depends(require_admin)], responses=ADMIN_RESPONSES)
def reload_ontology():
    """把產業本體重新載入 DuckDB，重複執行結果相同。"""
    try:
        loader = OntologyLoader(resolve_ontology_path())
        loader.load_and_transform()
        # 本體公司名稱即 seed 實體：重載後立即重算，下一次擷取就會用到
        apply_overrides_to_settings(settings)
        return {"status": "success", "message": "靜態 ontology 已重新載入 DuckDB。"}
    except Exception as e:
        logger.error(f"Failed to reload ontology: {e}", exc_info=True)
        # 例外內容（檔案路徑、SQL）只寫進日誌，不回給前端
        raise HTTPException(status_code=500, detail="ontology 重載失敗，請查看伺服器日誌。")