from datetime import datetime, timedelta, timezone

import pytest

from src.ingestion.scrapers.csv_scraper import CsvScraper, parse_published_at


@pytest.mark.parametrize(
    "value, expected",
    [
        ("2026-04-16", datetime(2026, 4, 16)),
        ("2026-04-16T00:00:00", datetime(2026, 4, 16)),  # processed_docs.jsonl 自己的格式
        ("2026-04-16 08:30", datetime(2026, 4, 16, 8, 30)),
        ("2026/04/16", datetime(2026, 4, 16)),
        ("2026/4/6", datetime(2026, 4, 6)),  # 單位數月日
        ("2026/04/16 08:30:15", datetime(2026, 4, 16, 8, 30, 15)),
        ("  2026-04-16  ", datetime(2026, 4, 16)),
    ],
)
def test_parse_published_at_accepts_common_formats(value, expected):
    assert parse_published_at(value) == expected


def test_parse_published_at_keeps_timezone():
    parsed = parse_published_at("2026-04-16T08:30:00+08:00")
    assert parsed.utcoffset() == timedelta(hours=8)
    assert parse_published_at("2026-04-16T00:00:00Z").tzinfo == timezone.utc


@pytest.mark.parametrize("value", ["", "昨天", "16/04/2026", "2026-13-01"])
def test_parse_published_at_rejects_garbage(value):
    assert parse_published_at(value) is None


def test_fetch_builds_documents_and_skips_bad_rows(tmp_path):
    csv_file = tmp_path / "news.csv"
    csv_file.write_text(
        # 標頭逗號後帶空格：scraper 必須先去空白再取欄位
        "title, summary, link, published_at\n"
        "台積電擴產, 先進封裝產能增加, https://example.com/a, 2026-04-16T00:00:00\n"
        "缺網址, 內容, , 2026-04-16\n"
        "日期壞掉, 內容, https://example.com/c, 昨天\n",
        encoding="utf-8",
    )
    docs = CsvScraper([str(csv_file)], source_type="local_csv").fetch()

    assert len(docs) == 1
    doc = docs[0]
    assert doc.source_url == "https://example.com/a"
    assert doc.content == "台積電擴產\n先進封裝產能增加"  # 標題 + 換行 + 摘要，參考文獻標題依賴這個格式
    assert doc.published_at == datetime(2026, 4, 16)
    assert doc.source_type == "local_csv"


def test_fetch_missing_file_returns_empty(tmp_path):
    assert CsvScraper([str(tmp_path / "nope.csv")]).fetch() == []
