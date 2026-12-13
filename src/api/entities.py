from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from typing import Dict, List, Optional

from src.api.security import require_admin
from src.indexer.engine import GraphIndexer
from src.indexer.schema import ENTITY_TYPES
from src.utils.logger import logger

router = APIRouter(prefix="/entities", tags=["Entities"])

# 例外內容（檔案路徑、儲存層細節）只寫進日誌，回應只給通用訊息，與全域錯誤處理一致

# --- Pydantic 請求模型 ---
# 舊版 updated_data 是 Dict[str, Any] 原樣交給 LightRAG：可以寫入 schema 外的類型（Person…）、
# 任意欄位或超長描述，管理介面反而成了繞過 schema（src/indexer/schema.py）的入口。
ENTITY_NAME_MAX = 100
DESCRIPTION_MAX = 4000


class EntityFields(BaseModel):
    """管理介面可以修改的實體欄位；其他欄位（source_id、file_path…）由擷取流程維護，不開放直接寫入。"""
    model_config = ConfigDict(extra="forbid")

    entity_name: Optional[str] = Field(default=None, min_length=1, max_length=ENTITY_NAME_MAX)
    entity_type: Optional[str] = Field(default=None, min_length=1, max_length=50)
    description: Optional[str] = Field(default=None, min_length=1, max_length=DESCRIPTION_MAX)


class EntityEditRequest(BaseModel):
    entity_name: str = Field(min_length=1, max_length=ENTITY_NAME_MAX)
    updated_data: EntityFields
    allow_rename: bool = True        # 預設開啟允許重新命名
    allow_merge: bool = False

class EntityMergeRequest(BaseModel):
    source_entities: List[str] = Field(min_length=1)
    target_entity: str = Field(min_length=1, max_length=ENTITY_NAME_MAX)
    merge_strategy: Optional[Dict[str, str]] = None
    target_entity_data: Optional[EntityFields] = None


async def _validated_fields(rag, entity_name: str, fields: Optional[EntityFields]) -> Optional[dict]:
    """把請求欄位轉成要交給 LightRAG 的 dict，並檢查類型。

    類型必須在 schema 內；唯一例外是「沿用節點現有的類型」：圖裡有 LightRAG 自動建立的 UNKNOWN 節點
    與舊版類型，只改描述時前端會原樣送回現有類型，不能因此拒絕。
    """
    if fields is None:
        return None
    data = fields.model_dump(exclude_none=True)
    new_type = data.get("entity_type")
    if new_type is not None:
        normalized = new_type.strip().lower()
        if normalized in ENTITY_TYPES:
            data["entity_type"] = normalized
        else:
            node = await rag.chunk_entity_relation_graph.get_node(entity_name)
            # 沒有類型的節點在 GET /entities 會顯示成 "Unknown"，前端原樣送回時視同未變更
            current = (node or {}).get("entity_type") or "Unknown"
            if new_type != current:
                raise HTTPException(
                    status_code=422,
                    detail=f"實體類型必須是 {', '.join(ENTITY_TYPES)} 之一（或維持原本的類型）。",
                )
    return data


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

        updated_data = await _validated_fields(rag, request.entity_name, request.updated_data)
        if not updated_data:
            raise HTTPException(status_code=422, detail="沒有要更新的欄位。")
        result = await rag.aedit_entity(
            entity_name=request.entity_name,
            updated_data=updated_data,
            allow_rename=request.allow_rename,
            allow_merge=request.allow_merge
        )
        return {"status": "success", "data": result}
    except HTTPException:
        raise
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

        target_entity_data = await _validated_fields(rag, request.target_entity, request.target_entity_data)
        result = await rag.amerge_entities(
            source_entities=request.source_entities,
            target_entity=request.target_entity,
            merge_strategy=request.merge_strategy,
            target_entity_data=target_entity_data
        )
        return {"status": "success", "data": result}
    except HTTPException:
        raise
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        logger.error(f"Failed to merge entities: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail="合併失敗，請查看伺服器日誌。")
