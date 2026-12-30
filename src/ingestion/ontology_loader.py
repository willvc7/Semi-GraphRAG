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


class OntologyFormatError(ValueError):
    """本體 JSON 的內容不符格式；訊息可直接顯示給使用者。"""


def _validate(nodes, edges) -> None:
    """寫入前檢查：載入會移除檔案中沒有的資料，空的或殘缺的檔案不可清掉現有本體。"""
    if not isinstance(nodes, list) or not nodes:
        raise OntologyFormatError("graph.nodes 沒有任何公司")
    if not isinstance(edges, list):
        raise OntologyFormatError("graph.edges 不是清單")
    for i, node in enumerate(nodes):
        if not isinstance(node, dict) or not str(node.get("name") or "").strip():
            raise OntologyFormatError(f"graph.nodes 第 {i + 1} 筆缺少 name")
    for i, edge in enumerate(edges):
        if not isinstance(edge, dict) or not edge.get("source") or not edge.get("target"):
            raise OntologyFormatError(f"graph.edges 第 {i + 1} 筆缺少 source 或 target")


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

    def _delete_missing(self, table: str, key: str, keep: list) -> int:
        """刪除主鍵不在 keep 中的列，回傳刪除筆數（table / key 為程式內常數，不接受外部輸入）。"""
        return self.repo.conn.execute(
            f"DELETE FROM {table} WHERE NOT list_contains(?::VARCHAR[], {key})", [keep]
        ).fetchone()[0]

    def load_and_transform(self) -> dict:
        """讓 DuckDB 與本體檔一致，回傳載入與移除的數量。"""
        try:
            return self._load_and_transform()
        finally:
            self.repo.close()

    def _load_and_transform(self) -> dict:
        logger.info("Starting static ontology ingestion")

        with open(self.json_path, 'r', encoding='utf-8') as f:
            try:
                data = json.load(f)
            except json.JSONDecodeError as e:
                raise OntologyFormatError(f"不是有效的 JSON（第 {e.lineno} 行）")

        graph = data.get("graph") if isinstance(data, dict) else None
        if not isinstance(graph, dict):
            raise OntologyFormatError("缺少 graph 物件")
        raw_nodes = graph.get("nodes")
        raw_edges = graph.get("edges") or []
        category_mapping = data.get("category_mapping") or {}

        _validate(raw_nodes, raw_edges)

        # 建立【英文ID路徑 -> 中文分類名稱】的反向對照表
        id_to_chinese_name_map = {v: k for k, v in category_mapping.items()}

        # 建立 公司名稱 -> ID 的對照表
        name_to_id_map = {}
        for node in raw_nodes:
            new_id = self._get_symbol_or_id(node)
            name_to_id_map[node["name"]] = new_id

        # 處理實體 Entities - 公司（同一 ID 以先出現的為準）
        entities = {}
        for node in raw_nodes:
            entity_id = self._get_symbol_or_id(node)
            name = node["name"]
            if entity_id in entities:
                logger.warning(f"本體中「{name}」與「{entities[entity_id][1]}」的代號相同（{entity_id}），只保留後者")
                continue
            entities[entity_id] = (entity_id, name, "company", node.get("layer", "unknown"))
        company_count = len(entities)

        # 處理 Edges 並動態補齊 Category 節點
        relationships = {}
        now = datetime.now().isoformat()
        
        for edge in raw_edges:
            source_name = edge.get("source")
            target_raw = edge.get("target")
            level = edge.get("level", "unknown")
            
            source_id = name_to_id_map.get(source_name)
            if source_id is None:
                # 照寫會留下一條指向不存在節點的邊
                logger.warning(f"略過本體關係：來源公司「{source_name}」不在 graph.nodes 中")
                continue

            if target_raw not in entities:
                # 優先尋找中文名稱，找不到才退回使用最後一段英文
                cat_display_name = id_to_chinese_name_map.get(target_raw, target_raw.split('.')[-1])
                
                # 將 Category 節點加入實體清單中，層級直接寫入 level (即 upstream/midstream/downstream)
                entities[target_raw] = (target_raw, cat_display_name, "category", level)
            
            # 以 (source, target, relation) 產生固定 ID：重複載入冪等，來源 JSON 本身的重複邊也只留一筆
            edge_id = self._edge_id(source_id, target_raw, "belongs_to")
            relationships[edge_id] = (edge_id, source_id, target_raw, "belongs_to", now, True)

        # 批次寫入 DuckDB
        try:
            self.repo.conn.execute("BEGIN TRANSACTION;")
            
            # 兩張表都只由本載入器寫入，因此以本體檔為準：新增、更新，再移除檔案中已不存在的資料。
            # 只增不減的話，換掉範例本體後，範例公司會一直留在圖上並繼續當 seed。
            self.repo.conn.executemany("""
                INSERT INTO Entities (entity_id, name, entity_type, layer) VALUES (?, ?, ?, ?)
                ON CONFLICT (entity_id) DO UPDATE SET
                    name = excluded.name, entity_type = excluded.entity_type, layer = excluded.layer;
            """, list(entities.values()))
            removed_entities = self._delete_missing("Entities", "entity_id", list(entities))

            # 固定 ID 之外的邊（含舊版以隨機 ID 重複寫入的）一併移除
            removed_edges = self._delete_missing("Relationships", "edge_id", list(relationships))
            if relationships:
                self.repo.conn.executemany("""
                    INSERT OR IGNORE INTO Relationships
                        (edge_id, source_id, target_id, relation_type, timestamp, is_current)
                    VALUES (?, ?, ?, ?, ?, ?);
                """, list(relationships.values()))

            self.repo.conn.execute("COMMIT;")
            logger.info(
                f"Ontology loaded: {len(entities)} entities, {len(relationships)} edges; "
                f"removed {removed_entities} entities, {removed_edges} edges"
            )
            return {
                "companies": company_count,
                "categories": len(entities) - company_count,
                "edges": len(relationships),
                "removed_entities": removed_entities,
                "removed_edges": removed_edges,
            }

        except Exception as e:
            self.repo.conn.execute("ROLLBACK;")
            logger.error("Failed to insert ontology to DB", error=str(e))
            # 不可吞錯：/admin/ontology/reload 需據此回傳 500，而非假的 success
            raise

if __name__ == "__main__":
    loader = OntologyLoader(resolve_ontology_path())
    loader.load_and_transform()