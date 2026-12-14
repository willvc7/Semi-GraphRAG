"""擷取流程的 checkpoint 順序：文件送進 LightRAG 成功後要「立刻」寫入 processed_docs.jsonl / seen_urls。

若 commit 排在續傳（resume_stuck_docs）之後，續傳拋例外時文件已在 LightRAG 卻不在引用語料中，
所有引用這些文件的回答都會驗證失敗。
"""
import json

import pytest

import src.tasks.ingest as ingest
from src.ingestion.pipeline import ETLPipeline

CSV = (
    "title,summary,link,published_at\n"
    "台積電與三星電子競爭,先進製程晶圓代工,https://example.com/a,2026-04-16\n"
)
SEEDS = ["台積電", "三星電子"]


class FakeIndexer:
    def __init__(self, ingest_error=None, resume_error=None, doc_errors=()):
        self.doc_errors = list(doc_errors)
        self.ingest_error = ingest_error
        self.resume_error = resume_error
        self.events = []

    async def ensure_initialized(self):
        pass

    async def ingest_documents(self, docs):
        self.events.append("ingest")
        if self.ingest_error:
            raise self.ingest_error

    async def resume_stuck_docs(self):
        self.events.append("resume")
        if self.resume_error:
            raise self.resume_error
        return 0

    async def normalize_graph(self):
        self.events.append("normalize")

    async def unindexed_errors(self):
        return self.doc_errors


@pytest.fixture
def env(tmp_path, monkeypatch):
    csv_file = tmp_path / "news.csv"
    csv_file.write_text(CSV, encoding="utf-8")
    out = tmp_path / "processed"
    # 不可寫到真正的 data/processed
    monkeypatch.setattr(ingest, "ETLPipeline", lambda seed_entities: ETLPipeline(seed_entities, output_dir=str(out)))

    def run(indexer):
        monkeypatch.setattr(ingest, "indexer_instance", indexer)
        return ingest._run_pipeline_locked(
            feed_urls=[], csv_paths=[str(csv_file)], seed_entities=SEEDS, csv_source_type="local_csv", job_id=None
        )

    def committed_urls():
        path = out / "processed_docs.jsonl"
        if not path.exists():
            return []
        return [json.loads(line)["source_url"] for line in path.read_text(encoding="utf-8").splitlines()]

    return run, committed_urls


async def test_commit_happens_before_resume_even_if_resume_fails(env):
    run, committed_urls = env
    indexer = FakeIndexer(resume_error=RuntimeError("429 quota"))
    with pytest.raises(RuntimeError):
        await run(indexer)
    assert indexer.events == ["ingest", "resume"]
    assert committed_urls() == ["https://example.com/a"]


async def test_failed_ingest_does_not_commit(env):
    run, committed_urls = env
    with pytest.raises(RuntimeError):
        await run(FakeIndexer(ingest_error=RuntimeError("LightRAG down")))
    # 沒送進 LightRAG 就不可標記為已處理，下次執行才會重新提交
    assert committed_urls() == []


async def test_successful_run_commits_resumes_and_normalizes(env):
    run, committed_urls = env
    indexer = FakeIndexer()
    result = await run(indexer)
    assert result == {"status": "success", "parsed": 1, "valid": 1, "resumed": 0}
    assert indexer.events == ["ingest", "resume", "normalize"]
    assert committed_urls() == ["https://example.com/a"]

async def test_documents_that_fail_to_index_fail_the_job(env):
    run, committed_urls = env
    result = await run(FakeIndexer(doc_errors=["Failed to connect to Ollama at C:/secret/path"]))
    assert result["status"] == "error"
    assert result["reason"].startswith("1 篇文件索引失敗") and "Ollama" in result["reason"]
    assert "secret" not in result["reason"]  # reason 會公開，不可帶原始錯誤字串
    assert (result["parsed"], result["valid"]) == (1, 1)
    assert committed_urls() == ["https://example.com/a"]  # 已送進 LightRAG，下次續跑
