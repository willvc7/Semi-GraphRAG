import os
import asyncio
import networkx as nx
from typing import Any, Dict, List, Optional
from fastapi import HTTPException
from src.utils.logger import logger
from src.query.duckdb_impl import DuckDBRepository
from src.indexer.schema import LEGACY_TYPE_MAP, relation_type_of, relation_types_of

DYNAMIC_GRAPH_PATH = os.getenv("DYNAMIC_GRAPH_PATH", "data/index_output/lightrag_workspace/graph_chunk_entity_relation.graphml")

def normalize_id(raw_id: Any) -> str:
    if raw_id is None:
        return ""
    s = str(raw_id).strip()

    while (s.startswith('"') and s.endswith('"')) or (s.startswith("'") and s.endswith("'")):
        s = s[1:-1].strip()
    
    s = "".join(ch for ch in s if ch.isprintable()) 
    
    return s.strip()

def _sync_read_graphml() -> Optional[nx.Graph]:
    if os.path.exists(DYNAMIC_GRAPH_PATH):
        return nx.read_graphml(DYNAMIC_GRAPH_PATH)
    return None

class GraphService:
    def __init__(self):
        pass

    @staticmethod
    def _build_core_subgraph(nodes, links, top_companies):
        """從合併後的全圖取「核心子圖」：分類節點 + 度數前 K 家公司 + 兩端皆在選集內的邊。

        剔除孤立節點；若結果過少則退回依全節點度數取前 K。
        """
        from collections import Counter

        deg = Counter()
        for l in links:
            s, t = l.get("source"), l.get("target")
            if s is not None:
                deg[s] += 1
            if t is not None:
                deg[t] += 1

        category_ids = {n["id"] for n in nodes if str(n.get("entity_type", "")).lower() == "category"}
        companies = [n for n in nodes if str(n.get("entity_type", "")).lower() != "category"]
        companies.sort(key=lambda n: deg.get(n["id"], 0), reverse=True)
        selected = category_ids | {n["id"] for n in companies[:top_companies]}

        core_links = [l for l in links if l.get("source") in selected and l.get("target") in selected]
        linked_ids = set()
        for l in core_links:
            linked_ids.add(l["source"])
            linked_ids.add(l["target"])

        # 分類節點一律保留（供應鏈骨幹，即使暫無連邊）；非分類僅保留在子圖中有邊的節點
        keep_ids = category_ids | linked_ids

        # 退回：若核心子圖太小，改用全節點度數前 K（含非公司/分類節點）
        if len(keep_ids) < 3:
            all_sorted = sorted(nodes, key=lambda n: deg.get(n["id"], 0), reverse=True)
            fallback = {n["id"] for n in all_sorted[:max(top_companies + 20, 50)]}
            core_links = [l for l in links if l.get("source") in fallback and l.get("target") in fallback]
            keep_ids = fallback

        core_nodes = [n for n in nodes if n["id"] in keep_ids]
        return core_nodes, core_links

    async def export_hybrid_graph(self, mode: str = "full", top_companies: int = 30) -> Dict[str, List[Dict[str, Any]]]:
        logger.info("Exporting hybrid graph for 3D visualization (mode={mode}, top_companies={top})", mode=mode, top=top_companies)
        repo = DuckDBRepository()
        try:
            db_nodes = repo.get_nodes()
            nodes_dict = {}
            name_to_id_map = {}
            
            for n in db_nodes:
                ent_id = normalize_id(n.get("id"))
                ent_name = normalize_id(n.get("name"))
                
                n["id"] = ent_id
                nodes_dict[ent_id] = n
                
                if ent_name:
                    name_to_id_map[ent_name] = ent_id
            
            links = repo.get_edges()
            G = await asyncio.to_thread(_sync_read_graphml)
            
            if G is not None:
                for node_id, data in G.nodes(data=True):
                    clean_id = normalize_id(node_id)
                    
                    ent_type = (data.get("entity_type") or "dynamic_entity").lower()
                    # 舊版泛用抽取的類型（organization/artifact…）對應到現行 schema
                    ent_type = LEGACY_TYPE_MAP.get(ent_type, ent_type)
                    
                    # 【對齊邏輯】檢查 GraphML 的 ID 是不是 DB 裡的某個公司名稱
                    target = name_to_id_map.get(clean_id) or clean_id
                    
                    if target in nodes_dict:
                        logger.info(f"合併節點 GraphML ID '{clean_id}' -> DB ID '{target}'")
                        nodes_dict[target]["entity_type"] = ent_type
                        nodes_dict[target]["group"] = "dynamic"
                    else:
                        # 建立新節點
                        nodes_dict[target] = {
                            "id": target,
                            "name": clean_id,
                            "entity_type": ent_type,
                            "group": "dynamic"
                        }
                
                # 處理連線關係，也要進行 ID 對齊
                for u, v, data in G.edges(data=True):
                    clean_u = normalize_id(u)
                    clean_v = normalize_id(v)
                    
                    # 將連線的兩端轉換成 DB 標準 ID (如將 '世界先進' 轉為 '5347.TW')
                    target_u = name_to_id_map.get(clean_u) or clean_u
                    target_v = name_to_id_map.get(clean_v) or clean_v
                    
                    if target_u in nodes_dict and target_v in nodes_dict:
                        keywords = data.get("keywords", "dynamic_relation")
                        links.append({
                            "source": target_u,
                            "target": target_v,
                            "type": keywords,
                            # schema 關係類型（SUPPLIES_TO…），供前端篩選/著色；同一條邊可能有多個
                            "relation": relation_type_of(keywords),
                            "relations": relation_types_of(keywords),
                        })
                        
            final_nodes = list(nodes_dict.values())
            logger.info(f"Exported {len(final_nodes)} nodes and {len(links)} links")

            if mode == "core":
                core_nodes, core_links = self._build_core_subgraph(final_nodes, links, top_companies)
                logger.info(f"Core subgraph: {len(core_nodes)} nodes, {len(core_links)} links")
                return {"nodes": core_nodes, "links": core_links, "mode": "core"}

            return {"nodes": final_nodes, "links": links, "mode": "full"}
            
        except Exception as e:
            logger.error("Failed to export hybrid graph", exc_info=True)
            raise HTTPException(status_code=500, detail="Graph export failed")