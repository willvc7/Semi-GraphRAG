"""
清理 LightRAG 圖譜中的孤立節點（degree-0，無任何關係邊）。

背景
----
此版 LightRAG 的抽取使用內建泛用 prompt，曾產生大量非 company/technology/event
的雜訊實體（如新聞媒體、地點、泛用概念），這些實體多半沒有關係邊，
以孤立節點的形式殘留在 graphml / 實體向量庫中，並會在圖譜視覺化時被高亮成
「單顆沒有連線」的節點。

本腳本逐一呼叫 LightRAG 官方刪除 API（adelete_by_entity），同步清理：
graph（graphml）、entities_vdb（vdb_entities.json）、relationships_vdb。

使用：
    uv run python -m src.tasks.cleanup_isolated_entities
"""
import asyncio
from src.utils.logger import logger
from src.indexer.engine import GraphIndexer
from lightrag.utils_graph import adelete_by_entity


async def main() -> None:
    indexer = GraphIndexer()
    await indexer.ensure_initialized()
    rag = indexer.rag

    graph = rag.chunk_entity_relation_graph
    entities_vdb = rag.entities_vdb
    relationships_vdb = rag.relationships_vdb

    nodes = await graph.get_all_nodes()
    edges = await graph.get_all_edges()

    degree = {}
    for edge in edges:
        src = edge.get("source")
        tgt = edge.get("target")
        if src:
            degree[src] = degree.get(src, 0) + 1
        if tgt:
            degree[tgt] = degree.get(tgt, 0) + 1

    isolated = [n["id"] for n in nodes if degree.get(n["id"], 0) == 0]
    logger.info(f"Graph nodes={len(nodes)}, edges={len(edges)}, isolated(deg-0)={len(isolated)}")

    deleted = 0
    failed = 0
    for name in isolated:
        try:
            result = await adelete_by_entity(
                graph, entities_vdb, relationships_vdb, name
            )
            if getattr(result, "status", "") == "success":
                deleted += 1
            else:
                failed += 1
                logger.warning(
                    f"delete `{name}` -> status={getattr(result, 'status', '?')} msg={getattr(result, 'message', '')}"
                )
        except Exception as exc:
            failed += 1
            logger.error(f"delete `{name}` failed: {exc}", exc_info=True)

    logger.success(f"Cleanup finished: deleted={deleted}, failed={failed}")


if __name__ == "__main__":
    asyncio.run(main())
