"""本體路徑選擇與 repo 內範例本體的載入。"""
from pathlib import Path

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
