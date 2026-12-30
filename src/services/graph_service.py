import os
import asyncio
import networkx as nx
from typing import Any, Awaitable, Callable, Dict, List, Optional
from fastapi import HTTPException
from src.config.settings import settings
from src.utils.logger import logger
from src.query.duckdb_impl import DuckDBRepository
from src.indexer.normalizer import load_alias_names
from src.indexer.relation_direction import DirectionIndex, load_direction_index
from src.indexer.schema import LEGACY_TYPE_MAP, relation_type_of, relation_types_of

# 由 working_dir 推導，不另設路徑：兩者分開設定時只改一個，匯出會默默讀不到動態圖
WORKSPACE_DIR = settings.working_dir
DYNAMIC_GRAPH_PATH = os.path.join(WORKSPACE_DIR, "graph_chunk_entity_relation.graphml")

# 擷取中的 LightRAG 會直接覆寫 GraphML 與 LLM 快取（非原子寫入），匯出剛好撞上時讀到半個檔案，稍等重讀即可
READ_ATTEMPTS = 3
READ_RETRY_DELAY = 0.5

# 匯出回應 warnings 欄位的代碼：圖仍可用，但內容不完整，前端據此提示使用者
WARNING_DYNAMIC_GRAPH_UNAVAILABLE = "dynamic_graph_unavailable"
WARNING_DIRECTION_UNAVAILABLE = "relation_direction_unavailable"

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


async def _read_with_retry(label: str, read: Callable[[], Awaitable[Any]]) -> Any:
    for attempt in range(1, READ_ATTEMPTS + 1):
        try:
            return await read()
        except Exception as e:
            logger.warning(f"讀取{label}失敗（{attempt}/{READ_ATTEMPTS}）：{e}")
            if attempt == READ_ATTEMPTS:
                raise
            await asyncio.sleep(READ_RETRY_DELAY)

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
        for link in links:
            s, t = link.get("source"), link.get("target")
            if s is not None:
                deg[s] += 1
            if t is not None:
                deg[t] += 1

        category_ids = {n["id"] for n in nodes if str(n.get("entity_type", "")).lower() == "category"}
        companies = [n for n in nodes if str(n.get("entity_type", "")).lower() == "company"]
        companies.sort(key=lambda n: deg.get(n["id"], 0), reverse=True)
        selected = category_ids | {n["id"] for n in companies[:top_companies]}

        core_links = [link for link in links if link.get("source") in selected and link.get("target") in selected]
        linked_ids = set()
        for link in core_links:
            linked_ids.add(link["source"])
            linked_ids.add(link["target"])

        # 分類節點一律保留（供應鏈骨幹，即使暫無連邊）；非分類僅保留在子圖中有邊的節點
        keep_ids = category_ids | linked_ids

        # 退回：若核心子圖太小，改用全節點度數前 K（含非公司/分類節點）
        if len(keep_ids) < 3:
            all_sorted = sorted(nodes, key=lambda n: deg.get(n["id"], 0), reverse=True)
            fallback = {n["id"] for n in all_sorted[:max(top_companies + 20, 50)]}
            core_links = [link for link in links if link.get("source") in fallback and link.get("target") in fallback]
            keep_ids = fallback

        core_nodes = [n for n in nodes if n["id"] in keep_ids]
        return core_nodes, core_links

    async def export_hybrid_graph(self, mode: str = "full", top_companies: int = 30) -> Dict[str, List[Dict[str, Any]]]:
        logger.info("Exporting hybrid graph for 3D visualization (mode={mode}, top_companies={top})", mode=mode, top=top_companies)
        try:
            # 先讀完 DuckDB 就關閉連線，再做耗時的 GraphML 解析，不在解析期間佔著檔案鎖
            with DuckDBRepository() as repo:
                db_nodes = repo.get_nodes()
                links = repo.get_edges()
            nodes_dict = {}
            name_to_id_map = {}
            
            for n in db_nodes:
                ent_id = normalize_id(n.get("id"))
                ent_name = normalize_id(n.get("name"))
                
                n["id"] = ent_id
                nodes_dict[ent_id] = n
                
                if ent_name:
                    name_to_id_map[ent_name] = ent_id
            
            warnings: List[str] = []
            try:
                G = await _read_with_retry(" GraphML ", lambda: asyncio.to_thread(_sync_read_graphml))
            except Exception:
                logger.error("GraphML 無法讀取，本次只匯出靜態本體", exc_info=True)
                warnings.append(WARNING_DYNAMIC_GRAPH_UNAVAILABLE)
                G = None
            
            if G is not None:
                merged_count = 0
                for node_id, data in G.nodes(data=True):
                    clean_id = normalize_id(node_id)
                    
                    ent_type = (data.get("entity_type") or "dynamic_entity").lower()
                    ent_type = LEGACY_TYPE_MAP.get(ent_type, ent_type)
                    
                    # 【對齊邏輯】檢查 GraphML 的 ID 是不是 DB 裡的某個公司名稱
                    target = name_to_id_map.get(clean_id) or clean_id
                    
                    if target in nodes_dict:
                        # 每個對齊節點都印 INFO 會讓一次匯出產生上千行日誌；逐筆細節降為 DEBUG，總數另印一行
                        logger.debug(f"合併節點 GraphML ID '{clean_id}' -> DB ID '{target}'")
                        # 類型與供應鏈層級以本體為準：LLM 會把「基板」這類分類節點抽成 product，
                        # 照樣覆寫的話，分類節點會從核心視圖的骨幹中消失
                        merged_count += 1
                    else:
                        # 建立新節點
                        nodes_dict[target] = {
                            "id": target,
                            "name": clean_id,
                            "entity_type": ent_type,
                            "group": "dynamic"
                        }
                logger.info(f"GraphML 節點對齊 DuckDB 本體：{merged_count} 個")

                # graphml 的 source/target 只是 LightRAG 排序後的字母順序，方向要另外從原始抽取輸出還原
                try:
                    direction_index = await _read_with_retry(
                        "抽取快取", lambda: load_direction_index(WORKSPACE_DIR, list(G.nodes))
                    )
                except Exception:
                    logger.warning("無法還原關係方向，本次匯出的動態關係一律視為無方向", exc_info=True)
                    direction_index = DirectionIndex(votes={})

                # 抽取快取遺失時不會拋例外，只是一筆方向都查不到，同樣要讓使用者知道
                if G.number_of_edges() and not direction_index.votes:
                    warnings.append(WARNING_DIRECTION_UNAVAILABLE)

                def to_db_id(name: str) -> str:
                    # 將連線的兩端轉換成 DB 標準 ID (如將 '世界先進' 轉為 '5347.TW')
                    clean = normalize_id(name)
                    return name_to_id_map.get(clean) or clean

                directed_count = 0
                for u, v, data in G.edges(data=True):
                    target_u, target_v = to_db_id(u), to_db_id(v)
                    if target_u not in nodes_dict or target_v not in nodes_dict:
                        continue

                    keywords = data.get("keywords", "dynamic_relation")
                    relation = relation_type_of(keywords)
                    relations = relation_types_of(keywords)

                    # 同一條邊可能有多種關係，各自的方向不一定相同（A SUPPLIES_TO B、B DEPENDS_ON A）
                    directions = []
                    for rel in relations:
                        oriented = direction_index.direction(u, v, rel)
                        if oriented:
                            directions.append({
                                "relation": rel,
                                "source": to_db_id(oriented[0]),
                                "target": to_db_id(oriented[1]),
                            })

                    # 邊的 source/target 依主要關係類型的方向；方向未知（或對稱關係）時維持原順序且 directed=False
                    primary = next((d for d in directions if d["relation"] == relation), None)
                    if primary:
                        target_u, target_v = primary["source"], primary["target"]
                        directed_count += 1

                    links.append({
                        "source": target_u,
                        "target": target_v,
                        "type": keywords,
                        # schema 關係類型（SUPPLIES_TO…），供前端篩選/著色；同一條邊可能有多個
                        "relation": relation,
                        "relations": relations,
                        "directed": primary is not None,
                        "directions": directions,
                    })
                logger.info(f"關係方向：{directed_count}/{G.number_of_edges()} 條動態關係已還原方向")
                        
            final_nodes = list(nodes_dict.values())
            alias_names = load_alias_names()
            for node in final_nodes:
                aliases = alias_names.get(node.get("name"))
                if aliases:
                    node["aliases"] = aliases
            logger.info(f"Exported {len(final_nodes)} nodes and {len(links)} links")

            if mode == "core":
                core_nodes, core_links = self._build_core_subgraph(final_nodes, links, top_companies)
                logger.info(f"Core subgraph: {len(core_nodes)} nodes, {len(core_links)} links")
                return {"nodes": core_nodes, "links": core_links, "mode": "core", "warnings": warnings}

            return {"nodes": final_nodes, "links": links, "mode": "full", "warnings": warnings}
            
        except Exception:
            logger.error("Failed to export hybrid graph", exc_info=True)
            raise HTTPException(status_code=500, detail="Graph export failed")