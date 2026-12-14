"""評測腳本的計分邏輯與題組格式（不呼叫 LLM）。"""
import csv
import json
from pathlib import Path

import pytest

from src.query import doc_repository
from src.services import search_service
from src.tasks import eval_search as ev


def _source(n):
    return {"citation_id": n, "url": f"https://example.com/{n}", "title": f"標題{n}", "doc_id": str(n)}


def test_only_validation_failure_counts_as_refusal():
    assert ev.classify_error(500, ev.REFUSAL_DETAIL + "，請調整您的問題或稍後再試。") == "refused"
    assert ev.classify_error(500, "檢索與生成時發生連續錯誤，請稍後再試。") == "service_error"
    assert ev.classify_error(502, "LLM 配額不足") == "service_error"
    assert ev.classify_error(503, "尚未擷取任何新聞文件") == "service_error"


def test_citation_pairs_keep_trailing_citations_with_their_sentence():
    answer = "台積電供應輝達。[1]\n- AMD 也有需求 [1][2]。\n沒有引用的一句。"
    pairs = ev.citation_pairs(answer, [_source(1), _source(2)])
    assert [(p["sentence"], p["citation_id"]) for p in pairs] == [
        ("台積電供應輝達。[1]", 1),
        ("- AMD 也有需求 [1][2]。", 1),
        ("- AMD 也有需求 [1][2]。", 2),
    ]


def test_summary_excludes_service_errors_from_denominators():
    questions = [
        {"id": "A1", "answerable": True, "sources": ["https://example.com/1"]},
        {"id": "A2", "answerable": True, "sources": []},
        {"id": "A3", "answerable": True, "sources": []},
        {"id": "U1", "answerable": False, "sources": []},
        {"id": "U2", "answerable": False, "sources": []},
    ]
    results = {
        "A1": {"status": "answered", "answer": "甲。[1]", "sources": [_source(1)]},
        "A2": {"status": "refused", "answer": "", "sources": []},
        "A3": {"status": "service_error", "answer": "", "sources": []},
        "U1": {"status": "refused", "answer": "", "sources": []},
        "U2": {"status": "answered", "answer": "查不到。[2]", "sources": [_source(2)]},
    }
    summary = ev.summarize(questions, results, {"citation": {"A1-0": "支持", "U2-0": "不支持"}})
    assert summary["completed"] == 4
    assert summary["service_errors"] == 1
    assert summary["answerable_refused"] == [1, 2]
    assert summary["unanswerable_refused"] == [1, 2]
    assert summary["cited_expected_source"] == [1, 1]
    assert summary["citation_pairs"] == 2
    assert summary["human_citation_labels"] == {"支持": 1, "不支持": 1}


def test_labeling_page_escapes_article_text():
    questions = [{"id": "A1", "question": "q", "expected": "e", "answerable": True, "sources": []}]
    results = {"A1": {"status": "answered", "answer": "甲。[1]", "sources": [_source(1)]}}
    page = ev.labeling_page("r", questions, results, {"https://example.com/1": "</script><script>alert(1)"})
    assert "</script><script>alert(1)" not in page
    assert page.count("</script>") == 1


def test_labeling_page_only_links_web_urls():
    questions = [{"id": "A1", "question": "q", "expected": "e", "answerable": True, "sources": []}]
    bad = {"citation_id": 1, "url": "javascript:alert(1)", "title": "t", "doc_id": "1"}
    results = {"A1": {"status": "answered", "answer": "甲。[1]", "sources": [bad]}}
    page = ev.labeling_page("r", questions, results, {})
    assert "javascript:alert(1)" not in page


@pytest.mark.parametrize("target", ["missing", "empty"])
def test_report_refuses_a_directory_without_results(tmp_path, monkeypatch, target):
    (tmp_path / "empty").mkdir()
    monkeypatch.setattr("sys.argv", ["eval_search", "--report", str(tmp_path / target)])
    with pytest.raises(SystemExit, match="results.jsonl"):
        ev.main()
    assert list((tmp_path / "empty").iterdir()) == []


class _FakeIndexer:
    """依問題回傳固定結果；走真正的 SearchService，只換掉檢索與生成。"""

    def __init__(self):
        self.down = True
        self.closed = False
        self.invalidated = []

    async def ensure_initialized(self):
        pass

    async def invalidate_query_cache(self, question):
        self.invalidated.append(question)

    async def close(self):
        self.closed = True

    async def query(self, question, **kwargs):
        if question == "答得出":
            return "甲供應乙 [1]。\n\n### References\n- [1] https://example.com/1"
        if question == "服務中斷" and self.down:
            raise search_service.QueryFailedError("429 quota")
        return "沒有相關資料。"  # 沒有 References：引用驗證失敗


class _FakeDocRepo:
    async def document_count(self):
        return 1

    async def find_urls_by_titles(self, titles):
        return {t: {"url": t, "title": "標題", "doc_id": "1"} for t in titles}


async def test_run_records_each_outcome_and_resumes_only_service_errors(tmp_path, monkeypatch):
    indexer = _FakeIndexer()
    monkeypatch.setattr(search_service, "get_indexer", lambda: indexer)
    monkeypatch.setattr(doc_repository, "get_document_repository", _FakeDocRepo)
    questions = [{"id": i, "question": q} for i, q in (("A1", "答得出"), ("U1", "查不到"), ("S1", "服務中斷"))]

    await ev.run(tmp_path, questions, delay=0)

    results = ev._load_results(tmp_path)
    assert {i: r["status"] for i, r in results.items()} == {
        "A1": "answered", "U1": "refused", "S1": "service_error"}
    assert results["A1"]["sources"][0]["url"] == "https://example.com/1"
    assert results["U1"]["attempts"] > 1 and results["U1"]["warnings"]
    assert indexer.invalidated[0] == "答得出"  # 每題開跑前先清快取
    assert indexer.closed

    indexer.down = False
    await ev.run(tmp_path, questions, delay=0)

    lines = ev._read_jsonl(tmp_path / "results.jsonl")
    assert [r["id"] for r in lines] == ["A1", "U1", "S1", "S1"]
    assert ev._load_results(tmp_path)["S1"]["status"] == "refused"


def test_sample_questions_match_the_sample_news():
    with open("data/samples/sample_news.csv", encoding="utf-8-sig", newline="") as f:
        links = {row["link"] for row in csv.DictReader(f)}
    questions = ev._read_jsonl(Path("eval/sample_questions.jsonl"))
    assert {url for q in questions for url in q["sources"]} == links
    assert all(bool(q["sources"]) == q["answerable"] for q in questions)


def test_question_set_is_well_formed():
    questions = [json.loads(line) for line in ev.QUESTIONS.read_text(encoding="utf-8").splitlines() if line]
    assert len({q["id"] for q in questions}) == len(questions) == 30
    assert sum(q["answerable"] for q in questions) == 20
    assert all(q["question"] and q["expected"] for q in questions)