"""本體路徑選擇與 repo 內範例本體的載入。"""
import json
from pathlib import Path

import pytest

from src.ingestion import ontology_loader
from src.query.duckdb_impl import DuckDBRepository

SAMPLE = Path(__file__).resolve().parents[1] / ontology_loader.SAMPLE_ONTOLOGY_PATH


def test_falls_back_to_sample_when_full_ontology_missing(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert ontology_loader.resolve_ontology_path() == ontology_loader.SAMPLE_ONTOLOGY_PATH

    full = tmp_path / ontology_loader.FULL_ONTOLOGY_PATH
    full.parent.mkdir(parents=True)
    full.write_text("{}", encoding="utf-8")
    assert ontology_loader.resolve_ontology_path() == ontology_loader.FULL_ONTOLOGY_PATH


def test_sample_ontology_loads_idempotently(tmp_path, monkeypatch):
    monkeypatch.setenv("DB_PATH", str(tmp_path / "sample.duckdb"))

    for _ in range(2):
        ontology_loader.OntologyLoader(str(SAMPLE)).load_and_transform()

    with DuckDBRepository() as repo:
        counts = dict(repo.conn.execute(
            "SELECT entity_type, COUNT(*) FROM Entities GROUP BY entity_type"
        ).fetchall())
        edges = repo.conn.execute("SELECT COUNT(*) FROM Relationships").fetchone()[0]

    assert counts == {"company": 30, "category": 8}
    assert edges == 31


def write_ontology(path, nodes, edges, mapping=None):
    data = {"graph": {"nodes": nodes, "edges": edges}, "category_mapping": mapping or {}}
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    return str(path)


def db_contents():
    with DuckDBRepository() as repo:
        return {n["name"]: n for n in repo.get_nodes()}, repo.get_edges()


@pytest.fixture
def loaded_sample(tmp_path, monkeypatch):
    monkeypatch.setenv("DB_PATH", str(tmp_path / "reload.duckdb"))
    ontology_loader.OntologyLoader(str(SAMPLE)).load_and_transform()


def test_reload_mirrors_the_file(tmp_path, loaded_sample):
    # README 的流程：先載入範例，之後換成自己的本體。範例的公司不可留在圖上繼續當 seed
    symbol = db_contents()[0]["台積電"]["id"]
    path = write_ontology(
        tmp_path / "mine.json",
        nodes=[{"name": "台積電", "symbol": symbol, "layer": "changed"}, {"name": "新公司"}],
        edges=[{"source": "新公司", "target": "up.new", "level": "upstream"}],
        mapping={"新分類": "up.new"},
    )

    stats = ontology_loader.OntologyLoader(path).load_and_transform()

    nodes, edges = db_contents()
    assert set(nodes) == {"台積電", "新公司", "新分類"}
    assert nodes["台積電"]["group"] == "changed"
    assert edges == [{"source": "COMP_新公司", "target": "up.new", "type": "belongs_to"}]
    assert (stats["companies"], stats["categories"], stats["removed_entities"]) == (2, 1, 37)


@pytest.mark.parametrize(
    "nodes, edges",
    [([], []), ([{"symbol": "1"}], []), ([{"name": "A"}], [{"source": "A"}])],
    ids=["empty", "node-without-name", "edge-without-target"],
)
def test_invalid_file_leaves_existing_data(tmp_path, loaded_sample, nodes, edges):
    path = write_ontology(tmp_path / "bad.json", nodes, edges)
    with pytest.raises(ontology_loader.OntologyFormatError):
        ontology_loader.OntologyLoader(path).load_and_transform()
    assert len(db_contents()[0]) == 38


@pytest.mark.parametrize("content", ["{", "[]", "{}", '{"graph": null}'])
def test_non_ontology_json_is_a_format_error(tmp_path, loaded_sample, content):
    path = tmp_path / "bad.json"
    path.write_text(content, encoding="utf-8")
    with pytest.raises(ontology_loader.OntologyFormatError):
        ontology_loader.OntologyLoader(str(path)).load_and_transform()
    assert len(db_contents()[0]) == 38


def test_edge_from_unknown_company_is_skipped(tmp_path, monkeypatch, log_messages):
    monkeypatch.setenv("DB_PATH", str(tmp_path / "dangling.duckdb"))
    path = write_ontology(tmp_path / "d.json", [{"name": "A"}], [{"source": "不存在", "target": "up.x"}])
    ontology_loader.OntologyLoader(path).load_and_transform()
    nodes, edges = db_contents()
    assert (set(nodes), edges) == ({"A"}, [])
    assert any("不存在" in m for m in log_messages)
