import hashlib
import json
import os
from datetime import datetime
from src.query.duckdb_impl import DuckDBRepository
from src.utils.logger import logger

# 完整本體由使用者自備（gitignore）；repo 只附一份示範用的小型範例
FULL_ONTOLOGY_PATH = "data/ontology/static_ontology.json"
SAMPLE_ONTOLOGY_PATH = "data/ontology/static_ontology.sample.json"


def resolve_ontology_path() -> str:
    """有完整本體就用它，否則退回 repo 附的範例。"""
    return FULL_ONTOLOGY_PATH if os.path.exists(FULL_ONTOLOGY_PATH) else SAMPLE_ONTOLOGY_PATH


class OntologyLoader:
    def __init__(self, json_path: str):
        self.json_path = json_path
        self.repo = DuckDBRepository()

    def _get_symbol_or_id(self, node: dict) -> str:
        """優先使用股票代號，若無則產生 COMP_ 前綴 ID"""
        symbol = node.get("symbol")
        if symbol and str(symbol).strip() != "None" and str(symbol).strip() != "":
            return str(symbol)
        return f"COMP_{node.get('name')}"

    @staticmethod
    def _edge_id(source_id: str, target_id: str, relation_type: str) -> str:
        digest = hashlib.sha1(f"{source_id}|{target_id}|{relation_type}".encode("utf-8")).hexdigest()
        return f"EDGE_{digest[:16]}"

    def load_and_transform(self):
        # 載入完就關閉連線：/admin/ontology/reload 在 API 行程內呼叫，不關的話要等 GC 才釋放檔案鎖
        try:
            self._load_and_transform()
        finally:
            self.repo.close()

    def _load_and_transform(self):
        logger.info("Starting static ontology ingestion")

        with open(self.json_path, 'r', encoding='utf-8') as f:
            data = json.load(f)

        raw_nodes = data.get("graph", {}).get("nodes", [])
        raw_edges = data.get("graph", {}).get("edges", [])
        category_mapping = data.get("category_mapping", {})

        # 建立【英文ID路徑 -> 中文分類名稱】的反向對照表
        id_to_chinese_name_map = {v: k for k, v in category_mapping.items()}

        # 建立 公司名稱 -> ID 的對照表
        name_to_id_map = {}
        for node in raw_nodes:
            new_id = self._get_symbol_or_id(node)
            name_to_id_map[node["name"]] = new_id

        # 處理實體 Entities - 公司
        entities_to_insert = []
        for node in raw_nodes:
            entity_id = self._get_symbol_or_id(node)
            name = node.get("name", "")
            
            # 從節點資訊中取得層級
            layer = node.get("layer", "unknown") 
            
            entities_to_insert.append((
                entity_id, 
                name, 
                "company", 
                layer
            ))

        # 處理 Edges 並動態補齊 Category 節點
        category_nodes = set()
        relationships_to_insert = []
        seen_edge_ids = set()
        now = datetime.now().isoformat()
        
        for edge in raw_edges:
            source_name = edge.get("source")
            target_raw = edge.get("target")
            level = edge.get("level", "unknown")
            
            source_id = name_to_id_map.get(source_name, source_name)

            if target_raw not in category_nodes:
                category_nodes.add(target_raw)
                
                # 優先尋找中文名稱，找不到才退回使用最後一段英文
                cat_display_name = id_to_chinese_name_map.get(target_raw, target_raw.split('.')[-1])
                
                # 將 Category 節點加入實體清單中，層級直接寫入 level (即 upstream/midstream/downstream)
                entities_to_insert.append((
                    target_raw,
                    cat_display_name,
                    "category",
                    level
                ))
            
            # 以 (source, target, relation) 產生固定 ID，重複載入時才會被 INSERT OR IGNORE 擋下（冪等）
            edge_id = self._edge_id(source_id, target_raw, "belongs_to")
            if edge_id in seen_edge_ids:
                continue  # 來源 JSON 本身的重複邊
            seen_edge_ids.add(edge_id)

            relationships_to_insert.append((
                edge_id,
                source_id,
                target_raw,
                "belongs_to",
                now,
                True
            ))

        # 批次寫入 DuckDB
        try:
            self.repo.conn.execute("BEGIN TRANSACTION;")
            
            # 插入實體表 (Entities)
            entity_sql = """
                INSERT OR IGNORE INTO Entities (entity_id, name, entity_type, layer) 
                VALUES (?, ?, ?, ?);
            """
            for entity in entities_to_insert:
                self.repo.conn.execute(entity_sql, entity)
                
            # 插入關係表 (Relationships)
            # 舊版以隨機 UUID 當 edge_id，同一條邊可能已用別的 ID 存在，故再以三元組判斷是否已存在
            relation_sql = """
                INSERT OR IGNORE INTO Relationships (edge_id, source_id, target_id, relation_type, timestamp, is_current)
                SELECT ?, ?, ?, ?, ?, ?
                WHERE NOT EXISTS (
                    SELECT 1 FROM Relationships
                    WHERE source_id = ? AND target_id = ? AND relation_type = ?
                );
            """
            for rel in relationships_to_insert:
                self.repo.conn.execute(relation_sql, rel + (rel[1], rel[2], rel[3]))

            # 清掉舊版重複載入留下的重複邊（同一三元組只保留一筆），讓重載具自我修復能力
            removed = self.repo.conn.execute("""
                DELETE FROM Relationships WHERE edge_id IN (
                    SELECT edge_id FROM (
                        SELECT edge_id, ROW_NUMBER() OVER (
                            PARTITION BY source_id, target_id, relation_type ORDER BY edge_id
                        ) AS rn
                        FROM Relationships
                    ) WHERE rn > 1
                );
            """).fetchone()
            if removed and removed[0]:
                logger.warning(f"移除 {removed[0]} 筆重複的 ontology 關係邊")

            self.repo.conn.execute("COMMIT;")
            logger.info("Ontology loaded with Chinese Category Names and Layers!", 
                        entities=len(entities_to_insert), 
                        edges=len(relationships_to_insert))
            
        except Exception as e:
            self.repo.conn.execute("ROLLBACK;")
            logger.error("Failed to insert ontology to DB", error=str(e))
            # 不可吞錯：/admin/ontology/reload 需據此回傳 500，而非假的 success
            raise

if __name__ == "__main__":
    loader = OntologyLoader(resolve_ontology_path())
    loader.load_and_transform()