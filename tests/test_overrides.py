"""管理覆寫：None 代表「沿用 settings.yaml」，[] 代表「使用者明確停用」，兩者不可混用。"""
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

import src.config.overrides as ov
from src.ingestion.ontology_loader import SAMPLE_ONTOLOGY_PATH, OntologyLoader

RealOverrides = ov.AdminOverrides  # fixture 會把模組上的類別換成綁定暫存路徑的工廠

BASE_YAML = {
    "scrapers": {"rss_feeds": ["https://yaml.example/feed"], "csv_files": ["1.csv"]},
    "ontology": {"seed_entities": ["台積電"]},
}


@pytest.fixture
def overrides_path(tmp_path, monkeypatch):
    path = tmp_path / "admin_overrides.json"
    monkeypatch.setattr(ov, "AdminOverrides", lambda: RealOverrides(str(path)))
    monkeypatch.setattr(ov, "_load_base_yaml", lambda: BASE_YAML)
    monkeypatch.setattr(ov, "db_company_names", lambda db_path: ["三星電子"])
    return path


def fake_settings():
    return SimpleNamespace(scrapers={}, ontology={}, DB_PATH="unused.duckdb")


def write(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


def test_missing_file_means_use_settings_yaml(overrides_path):
    settings = fake_settings()
    ov.apply_overrides_to_settings(settings)
    assert settings.scrapers == {"rss_feeds": ["https://yaml.example/feed"], "csv_files": ["1.csv"]}


def test_null_uses_yaml_but_empty_list_disables(overrides_path):
    write(overrides_path, {"rss_feeds": [], "csv_files": None})
    settings = fake_settings()
    ov.apply_overrides_to_settings(settings)
    assert settings.scrapers["rss_feeds"] == []  # 明確停用：不可退回 yaml 的來源
    assert settings.scrapers["csv_files"] == ["1.csv"]


def test_set_sources_none_means_unchanged_and_reset_restores_yaml(overrides_path):
    store = RealOverrides(str(overrides_path))
    store.set_sources(rss_feeds=[], csv_files=["mine.csv"])
    store.set_sources(rss_feeds=None, csv_files=None)  # None = 不變更
    assert (store.rss_feeds, store.csv_files) == ([], ["mine.csv"])

    store.reset_sources()
    settings = fake_settings()
    ov.apply_overrides_to_settings(settings)
    assert settings.scrapers["rss_feeds"] == ["https://yaml.example/feed"]


def test_seed_entities_are_recomputed_not_appended(overrides_path):
    write(overrides_path, {"seed_entities_extra": ["艾司摩爾"]})
    settings = fake_settings()
    ov.apply_overrides_to_settings(settings)
    assert settings.ontology["seed_entities"] == sorted(["台積電", "三星電子", "艾司摩爾"])

    # 移除自訂 seed 後重新套用，要立即消失
    write(overrides_path, {"seed_entities_extra": []})
    ov.apply_overrides_to_settings(settings)
    assert settings.ontology["seed_entities"] == sorted(["台積電", "三星電子"])


def test_corrupt_file_falls_back_to_defaults(overrides_path):
    overrides_path.write_text("{not json", encoding="utf-8")
    store = RealOverrides(str(overrides_path))
    assert (store.rss_feeds, store.csv_files, store.seed_entities_extra) == (None, None, [])


def test_category_names_are_not_seeds(tmp_path, monkeypatch):
    # 分類詞（晶圓代工、IC 設計）當成 seed 的話，一家公司加一個分類詞就能通過「至少兩個實體」的過濾
    db_path = str(tmp_path / "seeds.duckdb")
    monkeypatch.setenv("DB_PATH", db_path)
    OntologyLoader(str(Path(__file__).resolve().parents[1] / SAMPLE_ONTOLOGY_PATH)).load_and_transform()

    names = ov.db_company_names(db_path)

    assert len(names) == 30
    assert "台積電" in names and "晶圓代工" not in names


def test_interrupted_save_keeps_previous_overrides(overrides_path, monkeypatch):
    RealOverrides(str(overrides_path)).set_seed_entities_extra(["艾司摩爾"])

    def crash(data, f, **kwargs):
        f.write('{"seed_')
        raise OSError("disk full")

    monkeypatch.setattr(ov.json, "dump", crash)
    with pytest.raises(OSError):
        RealOverrides(str(overrides_path)).set_seed_entities_extra([])

    assert RealOverrides(str(overrides_path)).seed_entities_extra == ["艾司摩爾"]
