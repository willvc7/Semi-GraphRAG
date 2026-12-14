"""評測腳本的計分邏輯與題組格式（不呼叫 LLM）。"""
import json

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


def test_question_set_is_well_formed():
    questions = [json.loads(line) for line in ev.QUESTIONS.read_text(encoding="utf-8").splitlines() if line]
    assert len({q["id"] for q in questions}) == len(questions) == 30
    assert sum(q["answerable"] for q in questions) == 20
    assert all(q["question"] and q["expected"] for q in questions)