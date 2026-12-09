from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from typing import Dict, Any, List, Optional

from src.api.security import require_admin
from src.indexer.engine import GraphIndexer
from src.utils.logger import logger

router = APIRouter(prefix="/entities", tags=["Entities"])

# 例外內容（檔案路徑、儲存層細節）只寫進日誌，回應只給通用訊息，與全域錯誤處理一致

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


async def _get_rag():
    """取得已初始化的 LightRAG 實例。

    不依賴 main.py lifespan 先初始化 singleton：TestClient、腳本或初始化失敗後重試時，
    直接取 indexer.rag 會拿到 None。ensure_initialized() 已初始化時是 no-op。
    """
    indexer = GraphIndexer()
    await indexer.ensure_initialized()
    return indexer.rag


# --- API 端點 ---

@router.get("")
async def list_all_entities():
    """取得 LightRAG 中所有的實體與屬性"""
    try:
        rag = await _get_rag()

        # 一次取回所有節點與屬性；舊版先取標籤再逐一 get_node，是 1 + N 次 I/O
        all_nodes = await rag.chunk_entity_relation_graph.get_all_nodes()
        entities_list = [
            {
                "name": node["id"],
                "type": node.get("entity_type", "Unknown"),
                "description": node.get("description", ""),
                "source_id": node.get("source_id", "N/A"),
                "file_path": node.get("file_path", "N/A"),
            }
            for node in all_nodes
        ]
        entities_list.sort(key=lambda e: e["name"])
        return {"status": "success", "data": entities_list}
    except Exception as e:
        logger.error(f"Failed to list entities: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail="無法取得實體列表，請查看伺服器日誌。")


@router.post("/edit", dependencies=[Depends(require_admin)])
async def edit_entity(request: EntityEditRequest):
    """編輯與重新命名實體"""
    try:
        rag = await _get_rag()

        result = await rag.aedit_entity(
            entity_name=request.entity_name,
            updated_data=request.updated_data,
            allow_rename=request.allow_rename,
            allow_merge=request.allow_merge
        )
        return {"status": "success", "data": result}
    except ValueError as e:
        # LightRAG 以 ValueError 回報使用者可修正的錯誤（實體不存在、名稱衝突），訊息可安全回傳
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        logger.error(f"Failed to edit entity {request.entity_name}: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail="更新與重新命名失敗，請查看伺服器日誌。")


@router.delete("/{entity_name}", dependencies=[Depends(require_admin)])
async def delete_entity(entity_name: str):
    """徹底刪除特定實體與其關聯的所有關係和向量"""
    try:
        rag = await _get_rag()

        # 優先嘗試異步刪除，否則降級使用同步刪除
        if hasattr(rag, "adelete_by_entity"):
            await rag.adelete_by_entity(entity_name)
        else:
            rag.delete_by_entity(entity_name)

        return {"status": "success", "message": f"Entity '{entity_name}' deleted successfully."}
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        logger.error(f"Failed to delete entity {entity_name}: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail="刪除失敗，請查看伺服器日誌。")


@router.post("/merge", dependencies=[Depends(require_admin)])
async def merge_entities(request: EntityMergeRequest):
    """合併實體"""
    try:
        rag = await _get_rag()

        result = await rag.amerge_entities(
            source_entities=request.source_entities,
            target_entity=request.target_entity,
            merge_strategy=request.merge_strategy,
            target_entity_data=request.target_entity_data
        )
        return {"status": "success", "data": result}
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        logger.error(f"Failed to merge entities: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail="合併失敗，請查看伺服器日誌。")
