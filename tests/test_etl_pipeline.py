import json
from datetime import datetime

import pytest

from src.config.settings import EtlConfig, settings
from src.ingestion.models import SemiconductorDocument
from src.ingestion.pipeline import ETLPipeline

SEEDS = ["台積電", "台積", "三星電子", "ASML", "ARM", "全新", "聯電", "力積"]


def make_doc(url: str, content: str) -> SemiconductorDocument:
    return SemiconductorDocument(
        doc_id=f"id_{abs(hash(url))}",
        source_url=url,
        source_type="rss",
        published_at=datetime(2026, 4, 16),
        content=content,
    )


@pytest.fixture
def pipeline(tmp_path):
    return ETLPipeline(SEEDS, output_dir=str(tmp_path))


def test_two_strong_entities_pass(pipeline):
    hits = pipeline._co_occurrence_filter("台積電與三星電子在先進製程上競爭激烈")
    assert sorted(hits) == ["三星電子", "台積電"]


def test_contained_seed_is_not_double_counted(pipeline):
    # 「台積」被「台積電」完整包含，只能算一個實體，否則單一公司的新聞也會通過 >=2 的門檻
    assert pipeline._co_occurrence_filter("台積電宣布擴產計畫，台積電股價上漲") == ["台積電"]


def test_ascii_names_match_on_word_boundaries(pipeline):
    assert pipeline._co_occurrence_filter("The farm uses ASML tools") == ["asml"]
    assert sorted(pipeline._co_occurrence_filter("ARM and ASML signed a deal")) == ["arm", "asml"]


def test_ambiguous_names_never_count(pipeline):
    # 「全新」在 settings.yaml 的 etl.ambiguous_seed_names：即使是半導體新聞也不計入
    assert pipeline._co_occurrence_filter("全新的晶圓廠由台積電興建") == ["台積電"]


def test_filter_lists_come_from_settings(tmp_path, monkeypatch):
    rules = EtlConfig(ambiguous_seed_names=["ASML"], domain_keywords=["CoWoS"], weak_seed_max_len=2)
    monkeypatch.setattr(settings, "etl", rules)
    p = ETLPipeline(SEEDS, output_dir=str(tmp_path))
    assert p._co_occurrence_filter("ASML 與台積電合作") == ["台積電"]
    assert p._co_occurrence_filter("聯電擴大晶圓合作") == []  # 「晶圓」已不在自訂的領域詞
    assert p._co_occurrence_filter("聯電擴大 CoWoS 合作") == ["聯電"]  # 領域詞不分大小寫


def test_weak_names_need_strong_entity_or_domain_keyword(pipeline):
    # 「聯電」「力積」是 <=2 字的弱實體：沒有強實體也沒有領域詞時不算
    assert pipeline._co_occurrence_filter("聯電與力積今天一起去吃飯") == []
    # 有領域詞「晶圓」就算
    assert sorted(pipeline._co_occurrence_filter("聯電與力積擴大晶圓代工合作")) == ["力積", "聯電"]


def test_chinese_names_ignore_whitespace(tmp_path):
    p = ETLPipeline(["SK海力士", "三星電子"], output_dir=str(tmp_path))
    assert sorted(p._co_occurrence_filter("SK 海力士 與 三星電子 供應 HBM")) == ["sk海力士", "三星電子"]


def test_process_dedups_urls_within_batch(pipeline):
    content = "台積電與三星電子在先進製程上競爭"
    docs = [make_doc("https://e.com/a", content), make_doc("https://e.com/a", content), make_doc("https://e.com/b", content)]
    valid = pipeline.process(docs)
    assert [d.source_url for d in valid] == ["https://e.com/a", "https://e.com/b"]


def test_process_writes_nothing(pipeline, tmp_path):
    pipeline.process([make_doc("https://e.com/a", "台積電與三星電子在先進製程上競爭")])
    # 過濾階段不可寫 checkpoint：要等 LightRAG 提交成功後由 commit() 寫
    assert not (tmp_path / "processed_docs.jsonl").exists()
    assert not (tmp_path / "seen_urls.txt").exists()


def test_commit_is_idempotent(pipeline, tmp_path):
    content = "台積電與三星電子在先進製程上競爭"
    docs = pipeline.process([make_doc("https://e.com/a", content), make_doc("https://e.com/b", content)])
    pipeline.commit(docs)
    pipeline.commit(docs)  # 重跑同一批不可重複寫入

    lines = (tmp_path / "processed_docs.jsonl").read_text(encoding="utf-8").splitlines()
    assert [json.loads(line)["source_url"] for line in lines] == ["https://e.com/a", "https://e.com/b"]
    seen = (tmp_path / "seen_urls.txt").read_text(encoding="utf-8").splitlines()
    assert seen == ["https://e.com/a", "https://e.com/b"]

    # 新的 pipeline 實例讀回 seen_urls，已處理的 URL 不會再進入過濾結果
    again = ETLPipeline(SEEDS, output_dir=str(tmp_path))
    assert again.process([make_doc("https://e.com/a", content)]) == []


def test_default_output_follows_processed_docs_path(tmp_path, monkeypatch):
    # 引用驗證讀 PROCESSED_DOCS_PATH；ETL 寫到別處的話，問答會一直以為沒有語料
    path = tmp_path / "custom" / "corpus.jsonl"
    monkeypatch.setattr(settings, "PROCESSED_DOCS_PATH", str(path))
    pipeline = ETLPipeline(SEEDS)
    pipeline.commit([make_doc("https://example.com/a", "台積電與三星電子在先進製程上競爭")])
    assert "https://example.com/a" in path.read_text(encoding="utf-8")
    assert (path.parent / "seen_urls.txt").exists()
