import duckdb
import pytest

from src.query.duckdb_impl import DuckDBRepository


@pytest.fixture
def db_path(tmp_path, monkeypatch):
    path = tmp_path / "test.duckdb"
    monkeypatch.setenv("DB_PATH", str(path))
    return str(path)


def test_context_manager_closes_connection(db_path):
    with DuckDBRepository() as repo:
        repo.conn.execute("INSERT INTO Entities VALUES ('2330', '台積電', 'company', 'L1')")
    with pytest.raises(duckdb.ConnectionException):
        repo.conn.execute("SELECT 1")
    # 關閉後可以重新開啟（同一行程內不需等 GC）
    with DuckDBRepository() as repo:
        assert [n["name"] for n in repo.get_nodes()] == ["台積電"]


def test_search_entities_treats_wildcards_literally(db_path):
    with DuckDBRepository() as repo:
        repo.conn.execute(
            "INSERT INTO Entities VALUES ('A', '100%_材料', 'company', 'L1'), ('B', '100X材料', 'company', 'L1')"
        )
        # % 與 _ 要以字面比對，不可當成 LIKE 萬用字元
        assert [e["name"] for e in repo.search_entities("100%_")] == ["100%_材料"]
        # 參數化查詢：引號不會造成 SQL 錯誤或注入
        assert repo.search_entities("x' OR '1'='1") == []

def test_db_path_without_directory(tmp_path, monkeypatch):
    # DB_PATH 只有檔名時 dirname 為空，不可呼叫 makedirs('')
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("DB_PATH", "g.duckdb")
    with DuckDBRepository():
        pass
    assert (tmp_path / "g.duckdb").exists()


def test_transient_file_lock_is_retried(db_path, monkeypatch):
    real_connect, calls = duckdb.connect, []

    def flaky(path):
        calls.append(path)
        if len(calls) == 1:
            raise duckdb.IOException("file is being used by another process")
        return real_connect(path)

    monkeypatch.setattr(duckdb, "connect", flaky)
    with DuckDBRepository() as repo:
        assert repo.get_nodes() == []
    assert len(calls) == 2


def test_persistent_file_lock_still_raises(db_path, monkeypatch):
    def locked(path):
        raise duckdb.IOException("file is being used by another process")

    monkeypatch.setattr(duckdb, "connect", locked)
    with pytest.raises(duckdb.IOException):
        DuckDBRepository()
