"""還原關係方向。

問題
----
LightRAG 1.4 以無向圖（nx.Graph）儲存關係，且合併邊時會把兩端依字串大小排序
（operate.py `if src_id > tgt_id: src_id, tgt_id = tgt_id, src_id`）。
因此 graphml 中的 source/target 只是字母順序：SUPPLIES_TO、CAUSES、DEPENDS_ON 等有向關係的
方向在圖上遺失，「台積電 SUPPLIES_TO 輝達」與「輝達 SUPPLIES_TO 台積電」也無從分辨。

做法
----
LLM 的原始抽取輸出仍保留方向（relation<|#|>來源<|#|>目標<|#|>關係類型,…），且 LightRAG
會把它存在 llm_response_cache（cache_type=extract）。這裡用 LightRAG 自己的 parser
（與實際建圖時同一個函式，名稱清理規則完全一致）重新解析這些輸出，依「關係類型 + 方向」計票，
圖譜匯出時再把每條邊轉回正確方向。不需要重新抽取，既有 workspace 立即適用。

名稱對齊：normalizer 會把別名、大小寫、公司字尾變體合併成 canonical 節點，原始輸出中的名稱
用同一套規則（normalize_key + 別名表）對應到現存節點；對不到或兩個方向票數相同時視為方向未知。
"""
import json
import logging
import os
from collections import Counter, defaultdict
from typing import Dict, Iterable, List, Optional, Tuple

from src.indexer.normalizer import load_alias_table, normalize_key
from src.indexer.schema import relation_types_of

LLM_CACHE_FILE = "kv_store_llm_response_cache.json"

# 無方向的關係：兩端對等，不需要（也不應該）判定方向
SYMMETRIC_RELATIONS = frozenset({"COMPETES_WITH"})

# (來源, 目標, keywords)
RawRelation = Tuple[str, str, str]

# 已解析過的抽取快取：快取 key → 該次輸出中的關係。抽取輸出寫入後不會再變，
# 因此快取檔每次被查詢寫入（mtime 改變）時只需解析新增的 key。
_parsed_entries: Dict[str, List[RawRelation]] = {}


def _read_extract_entries(cache_path: str) -> Dict[str, dict]:
    if not os.path.exists(cache_path):
        return {}
    with open(cache_path, "r", encoding="utf-8") as f:
        cache = json.load(f)
    return {
        key: entry
        for key, entry in cache.items()
        if isinstance(entry, dict)
        and entry.get("cache_type") == "extract"
        and isinstance(entry.get("return"), str)
    }


async def _parse_entry(key: str, entry: dict) -> List[RawRelation]:
    from lightrag.operate import _process_extraction_result
    from lightrag.prompt import PROMPTS

    text = entry["return"]
    if "relation" not in text:
        return []
    _nodes, edges = await _process_extraction_result(
        text,
        entry.get("chunk_id") or key,
        0,
        tuple_delimiter=PROMPTS["DEFAULT_TUPLE_DELIMITER"],
        completion_delimiter=PROMPTS["DEFAULT_COMPLETION_DELIMITER"],
    )
    return [
        (src, tgt, record.get("keywords") or "")
        for (src, tgt), records in edges.items()
        for record in records
    ]


async def load_extracted_relations(workspace: str) -> List[RawRelation]:
    """解析 workspace 抽取快取中的所有關係（保留 LLM 輸出的原始方向）。"""
    global _parsed_entries
    import asyncio

    entries = await asyncio.to_thread(_read_extract_entries, os.path.join(workspace, LLM_CACHE_FILE))

    # 只保留快取檔中仍存在的 key：workspace 重建後舊 key 不會再出現，長駐的 API 程序才不會無限累積。
    # 組成新的 dict 再整個換掉，不就地刪除，同時進行的另一次匯出才不會少掉正在用的關係
    parsed = {k: _parsed_entries[k] for k in entries if k in _parsed_entries}
    new_keys = [k for k in entries if k not in parsed]
    if new_keys:
        # 這些輸出建圖時已解析過一次，格式警告當時已記錄；重新解析時不再重複洗版
        lr_logger = logging.getLogger("lightrag")
        old_level = lr_logger.level
        lr_logger.setLevel(logging.ERROR)
        try:
            for key in new_keys:
                try:
                    parsed[key] = await _parse_entry(key, entries[key])
                except Exception:
                    parsed[key] = []
        finally:
            lr_logger.setLevel(old_level)

    _parsed_entries = parsed
    return [rel for key in entries for rel in parsed[key]]


class _NameResolver:
    """把原始抽取名稱對應到圖上現存的節點（與 normalizer 的合併規則一致）。"""

    def __init__(self, node_names: Iterable[str], alias_table: Dict[str, Tuple[str, str]]):
        self.exact = set(node_names)
        self.by_key: Dict[str, List[str]] = defaultdict(list)
        for name in self.exact:
            self.by_key[normalize_key(name)].append(name)
        self.alias_table = alias_table

    def _unique(self, key: str) -> Optional[str]:
        candidates = self.by_key.get(key) or []
        return candidates[0] if len(candidates) == 1 else None

    def resolve(self, name: str) -> Optional[str]:
        if name in self.exact:
            return name
        key = normalize_key(name)
        alias = self.alias_table.get(key)
        if alias:
            canonical = alias[0]
            if canonical in self.exact:
                return canonical
            hit = self._unique(normalize_key(canonical))
            if hit:
                return hit
        return self._unique(key)


class DirectionIndex:
    """(關係類型, 來源, 目標) 的出現次數；以多數決判定一條邊在某關係類型下的方向。"""

    def __init__(self, votes: Counter):
        self.votes = votes

    def direction(self, a: str, b: str, relation: Optional[str]) -> Optional[Tuple[str, str]]:
        """回傳 (來源, 目標)；對稱關係、無資料或兩方向票數相同時回傳 None。"""
        if not relation or relation in SYMMETRIC_RELATIONS:
            return None
        forward = self.votes.get((relation, a, b), 0)
        backward = self.votes.get((relation, b, a), 0)
        if forward > backward:
            return a, b
        if backward > forward:
            return b, a
        return None


def build_direction_index(
    relations: Iterable[RawRelation],
    node_names: Iterable[str],
    alias_table: Optional[Dict[str, Tuple[str, str]]] = None,
) -> DirectionIndex:
    resolver = _NameResolver(node_names, alias_table if alias_table is not None else load_alias_table())
    votes: Counter = Counter()
    for src, tgt, keywords in relations:
        source, target = resolver.resolve(src), resolver.resolve(tgt)
        if not source or not target or source == target:
            continue
        for relation in relation_types_of(keywords):
            votes[(relation, source, target)] += 1
    return DirectionIndex(votes)


async def load_direction_index(workspace: str, node_names: Iterable[str]) -> DirectionIndex:
    relations = await load_extracted_relations(workspace)
    return build_direction_index(relations, node_names)