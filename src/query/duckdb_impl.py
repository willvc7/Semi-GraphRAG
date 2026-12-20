import duckdb
from typing import List, Dict, Any
from src.query.repository import DataRepository
from src.utils.logger import logger
import os
from dotenv import load_dotenv

load_dotenv()

class DuckDBRepository(DataRepository):
    def __init__(self):
        self.db_path = os.getenv("DB_PATH", "data/index_output/semi_graph.duckdb")
        self._ensure_db_dir()
        self.conn = duckdb.connect(self.db_path)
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