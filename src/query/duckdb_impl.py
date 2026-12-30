import time

import duckdb
from typing import List, Dict, Any
from src.query.repository import DataRepository
from src.utils.logger import logger
import os
from dotenv import load_dotenv

load_dotenv()

# Windows 上關閉連線後立刻重開同一個檔，偶爾會得到「檔案正由另一個程序使用」（實測約 15 ms 後恢復）。
# 本體重載正是這個模式：不重試的話，重載後讀不到公司名稱，seed 會變成空的
CONNECT_ATTEMPTS = 5
CONNECT_RETRY_DELAY = 0.05


def _connect(db_path: str) -> duckdb.DuckDBPyConnection:
    for attempt in range(1, CONNECT_ATTEMPTS + 1):
        try:
            return duckdb.connect(db_path)
        except duckdb.IOException:
            # 真的被其他程序長時間佔用時，仍會在約 0.2 秒後照常拋出
            if attempt == CONNECT_ATTEMPTS:
                raise
            time.sleep(CONNECT_RETRY_DELAY)


class DuckDBRepository(DataRepository):
    def __init__(self):
        self.db_path = os.getenv("DB_PATH", "data/index_output/semi_graph.duckdb")
        self._ensure_db_dir()
        self.conn = _connect(self.db_path)
        self._init_schema()

    def close(self) -> None:
        self.conn.close()

    def __enter__(self) -> "DuckDBRepository":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def _ensure_db_dir(self):
        # DB_PATH 可能只是檔名（如 g.duckdb）：dirname 為空時 makedirs('') 會丟 FileNotFoundError
        db_dir = os.path.dirname(self.db_path)
        if db_dir:
            os.makedirs(db_dir, exist_ok=True)

    def _init_schema(self):
        logger.info("Initializing DuckDB schema")
        self.conn.execute("""
            CREATE TABLE IF NOT EXISTS Entities (
                entity_id VARCHAR PRIMARY KEY,
                name VARCHAR,
                entity_type VARCHAR,
                layer VARCHAR
            );
        """)
        self.conn.execute("""
            CREATE TABLE IF NOT EXISTS Relationships (
                edge_id VARCHAR PRIMARY KEY,
                source_id VARCHAR,
                target_id VARCHAR,
                relation_type VARCHAR,
                timestamp TIMESTAMP,
                is_current BOOLEAN
            );
        """)
        self.conn.execute("""
            CREATE TABLE IF NOT EXISTS Documents (
                doc_id VARCHAR PRIMARY KEY,
                source_url VARCHAR,
                published_at TIMESTAMP
            );
        """)

    def get_nodes(self) -> List[Dict[str, Any]]:
        result = self.conn.execute("SELECT entity_id as id, name, entity_type, layer as group FROM Entities").fetchdf()
        return result.to_dict('records')

    def get_edges(self) -> List[Dict[str, Any]]:
        result = self.conn.execute("SELECT source_id as source, target_id as target, relation_type as type FROM Relationships WHERE is_current = TRUE").fetchdf()
        return result.to_dict('records')

    def search_entities(self, keyword: str) -> List[Dict[str, Any]]:

        escaped = keyword.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        pattern = f"%{escaped}%"
        result = self.conn.execute(
            "SELECT * FROM Entities "
            "WHERE name LIKE ? ESCAPE '\\' OR entity_id LIKE ? ESCAPE '\\'",
            [pattern, pattern],
        ).fetchdf()
        return result.to_dict('records')