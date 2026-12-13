"""圖譜匯出的降級行為：讀不到動態圖或還原不了方向時仍回傳可用的圖，並標明哪裡不完整。"""
from pathlib import Path

import networkx as nx
import pytest

import src.services.graph_service as graph_service
from src.ingestion.ontology_loader import SAMPLE_ONTOLOGY_PATH, OntologyLoader

SAMPLE = Path(__file__).resolve().parents[1] / SAMPLE_ONTOLOGY_PATH


@pytest.fixture
def graph_path(tmp_path, monkeypatch):
    monkeypatch.setenv("DB_PATH", str(tmp_path / "export.duckdb"))
    OntologyLoader(str(SAMPLE)).load_and_transform()
    path = tmp_path / "graph.graphml"
    monkeypatch.setattr(graph_service, "DYNAMIC_GRAPH_PATH", str(path))
    monkeypatch.setattr(graph_service, "WORKSPACE_DIR", str(tmp_path))
    monkeypatch.setattr(graph_service, "GRAPHML_RETRY_DELAY", 0)
    return path


def write_graph(path):
    graph = nx.Graph()
    graph.add_node("台積電", entity_type="company")
    graph.add_node("輝達", entity_type="company")
    graph.add_edge("台積電", "輝達", keywords="SUPPLIES_TO,AI晶片")
    nx.write_graphml(graph, path)


async def export(**kwargs):
    return await graph_service.GraphService().export_hybrid_graph(**kwargs)


async def test_missing_dynamic_graph_is_not_a_warning(graph_path):
    result = await export()
    assert result["warnings"] == []
    assert len(result["nodes"]) == 38


@pytest.mark.parametrize("mode", ["full", "core"])
async def test_unreadable_graphml_still_returns_ontology(graph_path, mode):
    graph_path.write_text("<graphml><graph>", encoding="utf-8")  # 寫到一半的檔案

    result = await export(mode=mode)

    assert result["warnings"] == [graph_service.WARNING_DYNAMIC_GRAPH_UNAVAILABLE]
    assert result["nodes"]


async def test_graphml_read_is_retried(graph_path, monkeypatch):
    write_graph(graph_path)
    real_read = graph_service._sync_read_graphml
    calls = []

    def flaky():
        calls.append(1)
        if len(calls) == 1:
            raise ValueError("half written")
        return real_read()

    monkeypatch.setattr(graph_service, "_sync_read_graphml", flaky)

    result = await export()

    assert len(calls) == 2
    assert graph_service.WARNING_DYNAMIC_GRAPH_UNAVAILABLE not in result["warnings"]


async def test_direction_failure_is_reported(graph_path, monkeypatch):
    write_graph(graph_path)

    async def broken(workspace, names):
        raise RuntimeError("cache unreadable")

    monkeypatch.setattr(graph_service, "load_direction_index", broken)

    result = await export()

    assert result["warnings"] == [graph_service.WARNING_DIRECTION_UNAVAILABLE]
    dynamic = [link for link in result["links"] if "relation" in link and link["relation"] == "SUPPLIES_TO"]
    assert dynamic and dynamic[0]["directed"] is False


async def test_missing_extract_cache_is_reported(graph_path):
    write_graph(graph_path)  # tmp_path 下沒有抽取快取
    result = await export()
    assert result["warnings"] == [graph_service.WARNING_DIRECTION_UNAVAILABLE]
