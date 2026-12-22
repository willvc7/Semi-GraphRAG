"""維護腳本與長駐快取的邊界情況（不需要 LightRAG 初始化或 LLM）。"""
import asyncio
import json

import src.indexer.relation_direction as rd
from src.tasks.reindex_workspace import backup_and_wipe


def test_backup_and_wipe_handles_dotfiles_and_subdirs(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)  # 備份寫到相對路徑 .staging/
    ws = tmp_path / "ws"
    (ws / "sub").mkdir(parents=True)
    (ws / "a.json").write_text("{}")
    (ws / ".hidden").write_text("x")
    (ws / "sub" / "b.json").write_text("{}")

    backup = backup_and_wipe(str(ws), keep_extract_cache=False)

    assert list(ws.iterdir()) == []
    restored = {p.relative_to(tmp_path / backup).as_posix() for p in (tmp_path / backup).rglob("*")}
    assert restored == {"a.json", ".hidden", "sub", "sub/b.json"}


def _write_cache(ws, keys):
    # return 不含 "relation" 時不需呼叫 LightRAG 的解析器
    cache = {k: {"cache_type": "extract", "return": "no edges"} for k in keys}
    (ws / rd.LLM_CACHE_FILE).write_text(json.dumps(cache), encoding="utf-8")


async def test_parsed_entries_evicts_keys_gone_from_cache(tmp_path, monkeypatch):
    monkeypatch.setattr(rd, "_parsed_entries", {})
    _write_cache(tmp_path, ["old-1", "old-2"])
    await rd.load_extracted_relations(str(tmp_path))
    assert set(rd._parsed_entries) == {"old-1", "old-2"}

    # 快取被清空、workspace 重建後，舊 key 必須淘汰，長駐的 API 程序才不會無限累積
    _write_cache(tmp_path, ["new-1"])
    await rd.load_extracted_relations(str(tmp_path))
    assert set(rd._parsed_entries) == {"new-1"}


async def test_concurrent_loads_do_not_evict_each_other(tmp_path, monkeypatch):
    # 兩次匯出讀到不同的快取內容：後到的一次淘汰舊 key 時，不可讓先到的那次少掉關係
    a, b = tmp_path / "a", tmp_path / "b"
    a.mkdir()
    b.mkdir()
    _write_cache(a, ["a-1", "a-2"])
    _write_cache(b, ["b-1"])
    waiting, release = asyncio.Event(), asyncio.Event()

    async def fake_parse(key, entry):
        if key == "a-2":
            waiting.set()
            await release.wait()
        return [(key, "x", "PRODUCES")]

    monkeypatch.setattr(rd, "_parsed_entries", {})
    monkeypatch.setattr(rd, "_parse_entry", fake_parse)
    first = asyncio.create_task(rd.load_extracted_relations(str(a)))
    await waiting.wait()  # a-1 已解析、a-2 進行中
    assert [r[0] for r in await rd.load_extracted_relations(str(b))] == ["b-1"]
    release.set()
    assert [r[0] for r in await first] == ["a-1", "a-2"]
