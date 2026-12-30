"""SearchService 的引用驗證（防幻覺）與錯誤分類。

用假的 indexer 與文件庫取代 LightRAG 和 processed_docs.jsonl，不呼叫任何 LLM。
"""
import pytest
from fastapi import HTTPException

from src.config.settings import settings
from src.indexer.engine import QueryFailedError
from src.services.search_service import SearchService
from src.utils.errors import describe_service_failure, public_failure_reason

URL_A = "https://example.com/news/tsmc_cowos"  # 含底線：驗證時不可被當成 Markdown 強調符號剝掉
URL_B = "https://example.com/news/samsung-hbm4"


class FakeIndexer:
    """依序回傳預先排好的結果；元素是例外時就拋出。"""

    def __init__(self, *responses):
        self.responses = list(responses)
        self.calls = []
        self.invalidated = []

    async def query(self, query_text, **kwargs):
        self.calls.append(kwargs)
        result = self.responses.pop(0)
        if isinstance(result, Exception):
            raise result
        return result

    async def invalidate_query_cache(self, query):
        self.invalidated.append(query)


class FakeDocRepo:
    def __init__(self, urls=(URL_A, URL_B)):
        self.docs = {u: {"url": u, "title": f"標題 {u[-4:]}"} for u in urls}

    async def document_count(self):
        return len(self.docs)

    async def find_urls_by_titles(self, titles):
        return {t: self.docs[t] for t in titles if t in self.docs}


def answer(body: str, refs: dict[int, str]) -> str:
    lines = "\n".join(f"- [{n}] {url}" for n, url in refs.items())
    return f"{body}\n\n### References\n\n{lines}"


@pytest.fixture(autouse=True)
def three_retries(monkeypatch):
    monkeypatch.setattr(settings.llm.rag, "max_retries", 3)


async def search(indexer, repo=None, **kwargs):
    return await SearchService(repo or FakeDocRepo(), indexer).execute_search("問題", **kwargs)


async def test_valid_answer_renumbers_citations_by_first_appearance():
    indexer = FakeIndexer(answer("三星供應 HBM4 [2]，台積電擴產 CoWoS [1]。", {1: URL_A, 2: URL_B}))
    result = await search(indexer)

    assert result.answer == "三星供應 HBM4 [1]，台積電擴產 CoWoS [2]。"
    assert [(s.citation_id, s.url) for s in result.used_sources] == [(1, URL_B), (2, URL_A)]
    assert indexer.invalidated == []


async def test_grouped_citations_are_split():
    indexer = FakeIndexer(answer("兩家都擴產 [1, 2]。", {1: URL_A, 2: URL_B}))
    result = await search(indexer)
    assert result.answer == "兩家都擴產 [1][2]。"
    assert len(result.used_sources) == 2


async def test_unused_reference_entries_are_dropped():
    indexer = FakeIndexer(answer("台積電擴產 [1]。", {1: URL_A, 2: URL_B}))
    result = await search(indexer)
    assert [s.url for s in result.used_sources] == [URL_A]


async def test_hallucinated_url_retries_after_invalidating_cache():
    indexer = FakeIndexer(
        answer("台積電擴產 [1]。", {1: "https://fake.example/not-in-corpus"}),
        answer("台積電擴產 [1]。", {1: URL_A}),
    )
    result = await search(indexer)
    assert [s.url for s in result.used_sources] == [URL_A]
    assert indexer.invalidated == ["問題"]  # 失敗的那次回答要清掉快取，否則重試會拿到同一個幻覺回答


@pytest.mark.parametrize(
    "bad_answer",
    [
        "台積電擴產 [1]。",  # 沒有 References 區塊
        answer("台積電擴產 [美光]。", {1: URL_A}),  # 非數字引用
        answer("台積電擴產 [1]，三星跟進 [3]。", {1: URL_A}),  # [3] 在 References 裡找不到
        answer("台積電擴產。", {1: URL_A}),  # 內文完全沒有引用
    ],
    ids=["no-references", "non-numeric-tag", "dangling-citation", "no-in-text-citation"],
)
async def test_unverifiable_answers_are_rejected(bad_answer):
    indexer = FakeIndexer(bad_answer, bad_answer, bad_answer)
    with pytest.raises(HTTPException) as exc:
        await search(indexer)
    assert exc.value.status_code == 500
    assert len(indexer.invalidated) == 3


async def test_markdown_link_is_not_treated_as_bad_tag():
    indexer = FakeIndexer(answer("詳見[公告](https://example.com/x)，台積電擴產 [1]。", {1: URL_A}))
    result = await search(indexer)
    assert len(result.used_sources) == 1


async def test_ollama_failure_reports_ollama_not_llm():
    error = QueryFailedError("Query failed: Failed to connect to Ollama. Please check that Ollama is running")
    indexer = FakeIndexer(error, error, error)
    with pytest.raises(HTTPException) as exc:
        await search(indexer)
    assert exc.value.status_code == 502
    assert "Ollama" in exc.value.detail


async def test_empty_llm_output_is_a_502():
    indexer = FakeIndexer(None, "", None)
    with pytest.raises(HTTPException) as exc:
        await search(indexer)
    assert exc.value.status_code == 502


async def test_transient_failure_then_success():
    indexer = FakeIndexer(QueryFailedError("503 UNAVAILABLE"), answer("台積電擴產 [1]。", {1: URL_A}))
    result = await search(indexer)
    assert len(result.used_sources) == 1


async def test_empty_corpus_is_503_without_calling_llm():
    indexer = FakeIndexer()
    with pytest.raises(HTTPException) as exc:
        await search(indexer, repo=FakeDocRepo(urls=()))
    assert exc.value.status_code == 503
    assert indexer.calls == []


async def test_generation_params_are_passed_through():
    indexer = FakeIndexer(answer("台積電擴產 [1]。", {1: URL_A}))
    await search(indexer, mode="hybrid", temperature=0.7, response_length="short")
    assert indexer.calls[0] == {"mode": "hybrid", "temperature": 0.7, "response_length": "short"}


async def test_context_only_skips_citation_validation():
    indexer = FakeIndexer("-----Entities-----\n台積電 ...")
    result = await search(indexer, only_need_context=True)
    assert result.answer.startswith("-----Entities-----")
    assert result.used_sources == []


async def test_context_only_service_failure_is_502_not_404():
    indexer = FakeIndexer(QueryFailedError("Failed to connect to Ollama"))
    with pytest.raises(HTTPException) as exc:
        await search(indexer, only_need_context=True)
    assert exc.value.status_code == 502


@pytest.mark.parametrize(
    "message, expected",
    [
        ("Failed to connect to Ollama", "Ollama"),
        ("429 RESOURCE_EXHAUSTED", "配額"),
        ("You exceeded your current quota", "配額"),
        ("503 UNAVAILABLE. The model is overloaded", "過載"),
        ("404 NOT_FOUND models/gemini-x", "模型名稱"),
        ("request took 1503 ms", "請查看伺服器日誌"),  # 1503 不可被當成 503
        ("", "請查看伺服器日誌"),
    ],
)
def test_describe_service_failure(message, expected):
    assert expected in describe_service_failure(message)


def test_public_failure_reason_hides_internal_details():
    reason = public_failure_reason(PermissionError("denied: /srv/app/data/index_output/semi_graph.duckdb"), "abc123")
    assert "/srv" not in reason
    assert "PermissionError" in reason and "abc123" in reason
    assert "Ollama" in public_failure_reason(ConnectionError("Failed to connect to Ollama"), "abc123")


# --- References 條目格式容錯（比對仍要求與語料 URL 完全相等）---

@pytest.mark.parametrize(
    "ref_line",
    [
        f"- [1] {URL_A}",
        f"- [1] {URL_A}。",
        f"- [1] {URL_A}.",
        f"- [1] [台積電擴產]({URL_A})",
        f"- [1] {URL_A} 台積電擴產",
        f"- [1] **{URL_A}**",
        f"- [1] <{URL_A}>",
    ],
    ids=["plain", "fullwidth-period", "period", "markdown-link", "url-then-title", "bold", "angle-brackets"],
)
async def test_reference_line_formats_still_verify(ref_line):
    indexer = FakeIndexer(f"台積電擴產 [1]。\n\n### References\n\n{ref_line}")
    result = await search(indexer)
    assert [s.url for s in result.used_sources] == [URL_A]


async def test_reference_with_url_not_in_corpus_is_still_rejected():
    bad = "台積電擴產 [1]。\n\n### References\n\n- [1] [台積電擴產](https://example.com/news/fabricated)"
    indexer = FakeIndexer(bad, bad, bad)
    with pytest.raises(HTTPException) as exc:
        await search(indexer)
    assert exc.value.status_code == 500


# --- 方括號：範圍展開、非引用標記 ---

async def test_citation_range_is_expanded_and_verified():
    url_c = "https://example.com/news/micron"
    repo = FakeDocRepo(urls=(URL_A, URL_B, url_c))
    indexer = FakeIndexer(answer("三家同步擴產 [1-3]。", {1: URL_A, 2: URL_B, 3: url_c}))
    result = await search(indexer, repo)
    assert result.answer == "三家同步擴產 [1][2][3]。"
    assert [s.url for s in result.used_sources] == [URL_A, URL_B, url_c]


async def test_mixed_group_and_range_is_expanded():
    url_c = "https://example.com/news/micron"
    repo = FakeDocRepo(urls=(URL_A, URL_B, url_c))
    indexer = FakeIndexer(answer("擴產 [1, 2–3]。", {1: URL_A, 2: URL_B, 3: url_c}))
    result = await search(indexer, repo)
    assert result.answer == "擴產 [1][2][3]。"


@pytest.mark.parametrize(
    "body",
    [
        "台積電擴產 [1]，美光跟進 [美光]。",  # 非數字標記不指向任何來源
        "台積電擴產 [1]，三星跟進 [9]。",  # 只有 1 個來源，[9] 懸空
        "台積電擴產 [1-3]。",  # 範圍展開後 [2][3] 懸空
        "台積電擴產 [1]，展望 [2026]。",  # 年份寫成引用標記：無法和引用區分，拒答（由提示詞避免）
        "台積電擴產 [1]，[Q4] 營收創高。",
    ],
    ids=["named-tag", "out-of-range", "range-beyond-refs", "year-tag", "quarter-tag"],
)
async def test_unverifiable_bracket_tags_are_rejected(body):
    bad = answer(body, {1: URL_A})
    indexer = FakeIndexer(bad, bad, bad)
    with pytest.raises(HTTPException) as exc:
        await search(indexer)
    assert exc.value.status_code == 500


# --- 混合失敗的最終狀態碼 ---

async def test_service_failure_then_citation_failure_is_502():
    """重試被服務錯誤吃掉一部分時，問題不在使用者的提問：回 502，並註明其餘嘗試未通過驗證。"""
    no_refs = "台積電擴產 [1]。"
    indexer = FakeIndexer(QueryFailedError("429 RESOURCE_EXHAUSTED quota"), no_refs, no_refs)
    with pytest.raises(HTTPException) as exc:
        await search(indexer)
    assert exc.value.status_code == 502
    assert "引用驗證" in exc.value.detail


async def test_citation_failure_then_service_failure_is_502():
    no_refs = "台積電擴產 [1]。"
    indexer = FakeIndexer(no_refs, no_refs, QueryFailedError("503 UNAVAILABLE"))
    with pytest.raises(HTTPException) as exc:
        await search(indexer)
    assert exc.value.status_code == 502


async def test_only_citation_failures_stay_500():
    no_refs = "台積電擴產 [1]。"
    indexer = FakeIndexer(no_refs, no_refs, no_refs)
    with pytest.raises(HTTPException) as exc:
        await search(indexer)
    assert exc.value.status_code == 500


async def test_unexpected_query_error_is_a_service_failure():
    # 不是 QueryFailedError 的例外（連線中斷、初始化失敗）同樣是服務問題，不可回 500
    indexer = FakeIndexer(QueryFailedError("503 UNAVAILABLE"), ConnectionError("reset"), RuntimeError("429 quota"))
    with pytest.raises(HTTPException) as exc:
        await search(indexer)
    assert exc.value.status_code == 502
    assert "配額" in exc.value.detail


async def test_stream_broken_midway_is_retried():
    async def broken():
        yield "台積電"
        raise ConnectionError("stream reset")

    result = await search(FakeIndexer(broken(), answer("台積電擴產 [1]。", {1: URL_A})))
    assert result.answer == "台積電擴產 [1]。"


async def test_validation_crash_clears_cache_before_retry():
    class FlakyRepo(FakeDocRepo):
        calls = 0

        async def find_urls_by_titles(self, titles):
            self.calls += 1
            if self.calls == 1:
                raise OSError("corpus unreadable")
            return await super().find_urls_by_titles(titles)

    good = answer("台積電擴產 [1]。", {1: URL_A})
    indexer = FakeIndexer(good, good)
    result = await search(indexer, FlakyRepo())
    assert result.used_sources[0].url == URL_A
    assert indexer.invalidated == ["問題"]  # 不清掉的話，重試只會拿到同一份快取


async def test_context_only_unexpected_error_is_502():
    with pytest.raises(HTTPException) as exc:
        await search(FakeIndexer(ConnectionError("reset")), only_need_context=True)
    assert exc.value.status_code == 502
