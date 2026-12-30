"""抽取後的圖譜正規化：別名合併、舊類型修正、（選用）剔除 schema 外節點。

prompt 無法保證 LLM 百分之百遵守 schema，也無法保證同一實體每次都用同一個名稱
（實測舊圖譜中「三星／Samsung／三星電子」被拆成三個節點）。因此在抽取之後以程式把關：

1. 別名合併：data/ontology/entity_aliases.json 列出的別名，以及只差大小寫/空白的名稱
   （SK Hynix vs SK hynix），合併進同一個 canonical 節點（LightRAG amerge_entities，關係一併轉移）。
2. 類型修正：舊版類型可對應時改成新類型（organization→company 等，見 schema.LEGACY_TYPE_MAP）。
3. 非實體移除（自動）：data/ontology/non_entities.json 列出的媒體、股市指數、只發表預測的券商，
   以及描述符合規則的孤立節點。prompt 已禁止，但 LLM 仍會抽出；名單是確定性的，因此每次正規化都執行。
4. 剔除（需明確要求）：類型不在 schema 內、也無法對應的節點（person、data、content…）。

3、4 刪除節點後，只會再清掉「因此變成孤立」的節點；原本就孤立的 schema 內節點（例如只被提及、
沒有抽出關係的產品）保留，交由前端預設隱藏。

plan_normalization() 只讀圖、不寫入，可先 dry-run 檢視；apply_normalization() 才會修改。
"""
import json
import os
import re
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

from src.indexer.schema import ENTITY_TYPES, LEGACY_TYPE_MAP
from src.utils.logger import logger

ALIASES_PATH = os.path.join("data", "ontology", "entity_aliases.json")
NON_ENTITIES_PATH = os.path.join("data", "ontology", "non_entities.json")


_COMPANY_SUFFIX = re.compile(
    r"(股份有限公司|有限公司|公司|集團|控股|inc\.?|corp\.?|corporation|co\.?,?ltd\.?|ltd\.?)$"
)


def normalize_key(name: str) -> str:
    """比對用鍵：去除空白、轉小寫、去掉 LightRAG 可能殘留的引號與公司字尾。"""
    key = re.sub(r"\s+", "", (name or "").strip().strip('"').strip("'")).casefold()
    stripped = _COMPANY_SUFFIX.sub("", key)
    return stripped or key


def load_alias_table(path: str = ALIASES_PATH) -> Dict[str, Tuple[str, str]]:
    """回傳 normalize_key(名稱) → (canonical, type)，canonical 本身也收錄。"""
    if not os.path.exists(path):
        logger.warning(f"找不到別名表 {path}，僅做大小寫/空白合併")
        return {}
    with open(path, "r", encoding="utf-8") as f:
        data = json.load(f)
    table: Dict[str, Tuple[str, str]] = {}
    for item in data.get("entities", []):
        canonical = item["canonical"]
        etype = item.get("type", "company")
        for name in [canonical, *item.get("aliases", [])]:
            table[normalize_key(name)] = (canonical, etype)
    return table


def load_alias_names(path: str = ALIASES_PATH) -> Dict[str, List[str]]:
    """回傳 canonical → 別名清單，供搜尋比對：節點合併後只剩主名稱，用舊名稱仍要找得到。

    只影響搜尋便利性，因此讀取失敗時回傳空表，不讓整個列表或匯出跟著失敗。
    """
    try:
        with open(path, "r", encoding="utf-8") as f:
            return {item["canonical"]: list(item.get("aliases", [])) for item in json.load(f).get("entities", [])}
    except Exception as e:
        logger.warning(f"無法讀取別名表 {path}，搜尋將只比對主名稱：{e}")
        return {}


@dataclass
class NonEntityRules:
    names: Dict[str, str] = field(default_factory=dict)  # normalize_key(名稱) → 類別
    isolated_patterns: List["re.Pattern"] = field(default_factory=list)

    def reason(self, name: str, attrs: dict, degree: int) -> Optional[str]:
        category = self.names.get(normalize_key(name))
        if category:
            return f"名單:{category}"
        if degree == 0:
            desc = (attrs.get("description") or "")
            for p in self.isolated_patterns:
                if p.search(desc):
                    return f"孤立且描述符合:{p.pattern}"
        return None


def load_non_entity_rules(path: str = NON_ENTITIES_PATH) -> NonEntityRules:
    if not os.path.exists(path):
        return NonEntityRules()
    with open(path, "r", encoding="utf-8") as f:
        data = json.load(f)
    names = {
        normalize_key(name): category
        for category, items in (data.get("names") or {}).items()
        for name in items
    }
    patterns = [re.compile(p) for p in data.get("isolated_description_patterns", [])]
    return NonEntityRules(names=names, isolated_patterns=patterns)


@dataclass
class NormalizationPlan:
    # target → (sources, target_type)
    merges: Dict[str, Tuple[List[str], Optional[str]]] = field(default_factory=dict)
    retypes: Dict[str, str] = field(default_factory=dict)  # 節點 → 新類型
    removals: Dict[str, str] = field(default_factory=dict)  # 非實體節點 → 原因（自動刪除）
    prunes: List[str] = field(default_factory=list)  # schema 外節點（--prune 才刪除）

    def summary(self) -> dict:
        return {
            "merge_groups": len(self.merges),
            "merged_sources": sum(len(s) for s, _ in self.merges.values()),
            "retypes": len(self.retypes),
            "removals": len(self.removals),
            "prunes": len(self.prunes),
        }


def plan_normalization(
    nodes: Dict[str, dict],
    degrees: Dict[str, int],
    alias_table: Dict[str, Tuple[str, str]],
    non_entity_rules: Optional[NonEntityRules] = None,
) -> NormalizationPlan:
    """nodes: 節點名稱 → 屬性（需含 entity_type）；degrees: 節點名稱 → 度數。"""
    plan = NormalizationPlan()

    # 0. 非實體（媒體、股市指數…）：直接刪除，不參與合併
    rules = non_entity_rules or NonEntityRules()
    for name, attrs in nodes.items():
        reason = rules.reason(name, attrs, degrees.get(name, 0))
        if reason:
            plan.removals[name] = reason

    # 1. 分群：別名表優先，其次以 normalize_key 合併大小寫/空白變體
    groups: Dict[str, List[str]] = defaultdict(list)
    group_meta: Dict[str, Tuple[Optional[str], Optional[str]]] = {}
    for name in nodes:
        if name in plan.removals:
            continue
        key = normalize_key(name)
        if key in alias_table:
            canonical, etype = alias_table[key]
            gkey = "alias:" + canonical
            group_meta[gkey] = (canonical, etype)
        else:
            gkey = "key:" + key
            group_meta.setdefault(gkey, (None, None))
        groups[gkey].append(name)

    merged_away = set()
    for gkey, members in groups.items():
        canonical, etype = group_meta[gkey]
        if canonical is None:
            if len(members) < 2:
                continue
            # 無別名表定義：保留度數最高者（同分取名稱較短者）為目標
            canonical = sorted(members, key=lambda n: (-degrees.get(n, 0), len(n), n))[0]
        sources = [m for m in members if m != canonical]
        if not sources:
            continue
        if etype is None:
            etype = _target_type(canonical, members, nodes)
        if etype is None:
            # 整群都是 schema 外類型（如媒體名稱的大小寫變體）：不合併，交給剔除步驟
            continue
        plan.merges[canonical] = (sources, etype)
        merged_away.update(sources)

    # 2. 類型修正 / 剔除（合併來源會被併掉，不另外處理；合併目標的類型由合併時指定）
    for name, attrs in nodes.items():
        if name in merged_away or name in plan.merges or name in plan.removals:
            continue
        etype = (attrs.get("entity_type") or "").strip().lower()
        if etype in ENTITY_TYPES:
            continue
        mapped = LEGACY_TYPE_MAP.get(etype)
        if mapped:
            plan.retypes[name] = mapped
        else:
            plan.prunes.append(name)
    return plan


def _target_type(canonical: str, members: List[str], nodes: Dict[str, dict]) -> Optional[str]:
    """合併群組的目標類型：成員中第一個合法（或可對應）的類型。"""
    for name in [canonical, *members]:
        etype = ((nodes.get(name) or {}).get("entity_type") or "").strip().lower()
        if etype in ENTITY_TYPES:
            return etype
        if etype in LEGACY_TYPE_MAP:
            return LEGACY_TYPE_MAP[etype]
    return None


async def build_plan_from_rag(rag, alias_table=None, non_entity_rules=None) -> NormalizationPlan:
    graph = rag.chunk_entity_relation_graph
    raw_nodes = await graph.get_all_nodes()
    raw_edges = await graph.get_all_edges()
    nodes = {n["id"]: n for n in raw_nodes if n.get("id")}
    degrees: Dict[str, int] = defaultdict(int)
    for e in raw_edges:
        degrees[e.get("source")] += 1
        degrees[e.get("target")] += 1
    return plan_normalization(
        nodes,
        degrees,
        alias_table if alias_table is not None else load_alias_table(),
        non_entity_rules if non_entity_rules is not None else load_non_entity_rules(),
    )


async def _connected_ids(rag) -> set:
    connected = set()
    for e in await rag.chunk_entity_relation_graph.get_all_edges():
        connected.update((e.get("source"), e.get("target")))
    return connected


async def _delete_entities(rag, names, stats: dict, counter: str) -> None:
    for name in names:
        try:
            await rag.adelete_by_entity(name)
            stats[counter] += 1
        except Exception as e:
            stats["failed"] += 1
            logger.warning(f"[normalize] 刪除 {name} 失敗: {e}")


async def apply_normalization(rag, plan: NormalizationPlan, prune: bool = False) -> dict:
    """依計畫修改圖譜。每一步獨立 try/except：單一節點失敗不影響其他節點。

    注意：合併與改類型都會重新嵌入實體向量（耗用 embedding 配額，但量很小）。
    刪除節點後只清掉「因此變成孤立」的節點，原本就孤立的 schema 內節點不動。
    """
    stats = {"merged": 0, "retyped": 0, "removed": 0, "pruned": 0, "pruned_isolated": 0, "failed": 0}
    deleting = list(plan.removals) + (list(plan.prunes) if prune else [])
    connected_before = await _connected_ids(rag) if deleting else set()

    for target, (sources, etype) in plan.merges.items():
        try:
            target_data = {"entity_type": etype} if etype else None
            await rag.amerge_entities(
                source_entities=sources, target_entity=target, target_entity_data=target_data
            )
            stats["merged"] += len(sources)
            logger.info(f"[normalize] 合併 {sources} → {target}")
        except Exception as e:
            stats["failed"] += 1
            logger.warning(f"[normalize] 合併 {sources} → {target} 失敗: {e}")

    for name, etype in plan.retypes.items():
        try:
            await rag.aedit_entity(name, {"entity_type": etype}, allow_rename=False)
            stats["retyped"] += 1
        except Exception as e:
            stats["failed"] += 1
            logger.warning(f"[normalize] 修改 {name} 類型為 {etype} 失敗: {e}")

    if plan.removals:
        await _delete_entities(rag, plan.removals, stats, "removed")
        logger.info(f"[normalize] 移除非實體 {stats['removed']} 個：{list(plan.removals)[:20]}")
    if prune:
        await _delete_entities(rag, plan.prunes, stats, "pruned")

    if deleting:
        # 原本只連到被刪節點的實體會變成孤立節點，一併清除；原本就孤立的不動
        connected_after = await _connected_ids(rag)
        existing = {n.get("id") for n in await rag.chunk_entity_relation_graph.get_all_nodes()}
        orphaned = [n for n in connected_before - connected_after if n in existing]
        await _delete_entities(rag, orphaned, stats, "pruned_isolated")

    logger.info(f"[normalize] 完成：{stats}")
    return stats