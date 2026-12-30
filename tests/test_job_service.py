import asyncio

import pytest

import src.services.job_service as js
import src.tasks.ingest as ingest


@pytest.fixture
def service(tmp_path, monkeypatch):
    # 不可寫到真正的 data/processed/jobs.jsonl
    monkeypatch.setattr(js, "JOBS_FILE", str(tmp_path / "jobs.jsonl"))
    return js.JobService()


async def test_eviction_keeps_unfinished_jobs(service, monkeypatch):
    monkeypatch.setattr(service, "MAX_JOBS", 3)
    gate = asyncio.Event()

    async def slow(job_id):
        await gate.wait()
        return {"status": "ok"}

    async def fast(job_id):
        return {"status": "ok"}

    running = await service.submit("slow", slow)  # 最舊、但仍在執行
    await asyncio.sleep(0.01)
    for _ in range(4):
        await service.submit("fast", fast)
        await asyncio.sleep(0.01)

    assert service.get(running) is not None  # 舊版會把它刪掉，前端輪詢就 404
    assert len(service._jobs) == 3
    gate.set()
    await asyncio.sleep(0.01)
    assert service.get(running).status == js.STATUS_SUCCEEDED


async def test_failed_result_marks_job_failed(service):
    async def bad(job_id):
        return {"status": "error", "reason": "missing_sources_or_seed_entities"}

    async def boom(job_id):
        raise FileNotFoundError(r"C:\secret\internal\path\news.csv")

    async def quota(job_id):
        raise RuntimeError("429 RESOURCE_EXHAUSTED")

    a = await service.submit("x", bad)
    b = await service.submit("x", boom)
    c = await service.submit("x", quota)
    await asyncio.sleep(0.01)
    assert (service.get(a).status, service.get(a).reason) == ("failed", "missing_sources_or_seed_entities")

    # 未知例外：只回傳例外類型與 job_id，內部路徑不可出現在公開的 job 紀錄裡
    reason_b = service.get(b).reason
    assert service.get(b).status == "failed"
    assert "secret" not in reason_b
    assert "FileNotFoundError" in reason_b and b in reason_b

    # 已知原因照樣給使用者可行動的提示
    assert "配額" in service.get(c).reason


async def test_restart_marks_unfinished_jobs_interrupted(service):
    gate = asyncio.Event()

    async def slow(job_id):
        await gate.wait()
        return {}

    job_id = await service.submit("slow", slow)
    await asyncio.sleep(0.01)
    reloaded = js.JobService()  # 模擬重啟：從 jobs.jsonl 讀回
    assert reloaded.get(job_id).status == js.STATUS_FAILED
    assert reloaded.get(job_id).reason == "interrupted by restart"
    gate.set()
    await asyncio.sleep(0.01)


async def test_job_waiting_for_previous_ingestion_is_queued(service, monkeypatch):
    monkeypatch.setattr(ingest, "job_service", service)
    lock = asyncio.Lock()
    monkeypatch.setattr(ingest, "_pipeline_lock", lock)
    await lock.acquire()  # 模擬前一個擷取仍在執行
    entered = asyncio.Event()

    async def fake_locked(**kwargs):
        entered.set()
        return {"status": "ok"}

    monkeypatch.setattr(ingest, "_run_pipeline_locked", fake_locked)
    monkeypatch.setitem(ingest.settings.ontology, "seed_entities", ["台積電", "三星電子"])

    job_id = await service.submit(
        "test", lambda jid: ingest.run_ingestion_pipeline(rss_feeds=["https://example.com/feed"], csv_files=[], job_id=jid)
    )
    await asyncio.sleep(0.01)
    record = service.get(job_id)
    assert (record.status, record.stage) == ("queued", "waiting_for_previous")

    lock.release()
    await asyncio.wait_for(entered.wait(), 1)
    await asyncio.sleep(0.01)
    assert service.get(job_id).status == js.STATUS_SUCCEEDED


async def test_unreadable_record_does_not_drop_later_jobs(service):
    async def ok(job_id):
        return {"status": "ok"}

    first, second = await service.submit("x", ok), await service.submit("x", ok)
    await asyncio.sleep(0.01)
    with open(js.JOBS_FILE, encoding="utf-8") as f:
        lines = f.read().splitlines()
    with open(js.JOBS_FILE, "w", encoding="utf-8") as f:
        f.write("\n".join([lines[0], '{"job_id": ', lines[1]]))

    reloaded = js.JobService()
    assert reloaded.get(first) and reloaded.get(second)
