import logging
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel
from typing import Dict, Any, List, Optional

from src.indexer.engine import GraphIndexer

logger = logging.getLogger("semiconductor_api")
router = APIRouter(prefix="/entities", tags=["Entities"])

# --- Pydantic 請求模型 ---
class EntityEditRequest(BaseModel):
    entity_name: str
    updated_data: Dict[str, Any]
    allow_rename: bool = True        # 預設開啟允許重新命名
    allow_merge: bool = False

class EntityMergeRequest(BaseModel):
    source_entities: List[str]
    target_entity: str
    merge_strategy: Optional[Dict[str, str]] = None
    target_entity_data: Optional[Dict[str, Any]] = None


# --- API 端點 ---

@router.get("")
async def list_all_entities():
    """取得 LightRAG 中所有的實體與屬性"""
    try:
        indexer = GraphIndexer()
        rag = indexer.rag
        
        all_entity_names = await rag.chunk_entity_relation_graph.get_all_labels()
        entities_list = []
        
        for name in all_entity_names:
            node_data = await rag.chunk_entity_relation_graph.get_node(name)
            if node_data:
                entities_list.append({
                    "name": name,
                    "type": node_data.get("entity_type", "Unknown"),
                    "description": node_data.get("description", ""),
                    "source_id": node_data.get("source_id", "N/A"),
                    "file_path": node_data.get("file_path", "N/A")
                })
        return {"status": "success", "data": entities_list}
    except Exception as e:
        logger.error(f"Failed to list entities: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=f"無法取得實體列表: {str(e)}")


@router.post("/edit")
async def edit_entity(request: EntityEditRequest):
    """編輯與重新命名實體"""
    try:
        indexer = GraphIndexer()
        rag = indexer.rag
        
        result = await rag.aedit_entity(
            entity_name=request.entity_name,
            updated_data=request.updated_data,
            allow_rename=request.allow_rename,
            allow_merge=request.allow_merge
        )
        return {"status": "success", "data": result}
    except Exception as e:
        logger.error(f"Failed to edit entity {request.entity_name}: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=f"更新與重新命名失敗: {str(e)}")


@router.delete("/{entity_name}")
async def delete_entity(entity_name: str):
    """徹底刪除特定實體與其關聯的所有關係和向量"""
    try:
        indexer = GraphIndexer()
        rag = indexer.rag
        
        # 優先嘗試異步刪除，否則降級使用同步刪除
        if hasattr(rag, "adelete_by_entity"):
            await rag.adelete_by_entity(entity_name)
        else:
            rag.delete_by_entity(entity_name)
            
        return {"status": "success", "message": f"Entity '{entity_name}' deleted successfully."}
    except Exception as e:
        logger.error(f"Failed to delete entity {entity_name}: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=f"刪除失敗: {str(e)}")


@router.post("/merge")
async def merge_entities(request: EntityMergeRequest):
    """合併實體"""
    try:
        indexer = GraphIndexer()
        rag = indexer.rag
        
        result = await rag.amerge_entities(
            source_entities=request.source_entities,
            target_entity=request.target_entity,
            merge_strategy=request.merge_strategy,
            target_entity_data=request.target_entity_data
        )
        return {"status": "success", "data": result}
    except Exception as e:
        logger.error(f"Failed to merge entities: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=f"合併失敗: {str(e)}")