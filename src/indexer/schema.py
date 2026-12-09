"""半導體供應鏈知識圖譜的 schema 定義（單一真實來源）。

抽取提示詞、抽取後正規化（normalizer）、圖譜稽核（graph_audit）與圖譜匯出都從這裡取值，
修改類型或關係時只需要改這個檔案（以及 extraction_prompt.py 的範例）。

設計取捨（詳見 docs 與 AGENTS.md）：
- 實體類型比最初的 company/technology/event 多出 product 與 location：
  材料（WF₆、氦氣）、設備（EUV 機台）、晶圓廠所在地都是供應鏈風險分析的核心資訊，
  舊 schema 沒有位置放，會被硬塞進錯的類型或直接丟失。
- 人物、媒體、日期、數字不抽成節點：它們放在關係描述裡即可，抽成節點只會製造雜訊。
- 關係的 keywords 採「關係類型,主題詞…」格式：關係類型供結構化查詢，主題詞保留給檢索，
  因為 LightRAG 會把 keywords 拿去做向量檢索（global/hybrid 模式最依賴），
  只放關係代號會讓檢索失去主題資訊。
  注意 LightRAG 合併同一條邊時會把 keywords 去重並「排序」（operate.py `",".join(sorted(...))`），
  所以關係類型不一定在第一個詞；讀取時一律用 relation_types_of() 掃描全部詞。
"""

ENTITY_TYPES = ["company", "technology", "product", "event", "location"]

ENTITY_TYPE_DEFINITIONS = {
    "company": "企業（含晶圓代工、IDM、設備商、材料商、客戶）。政府機關、媒體、研究機構不屬於此類，不要抽成節點。",
    "technology": "製程、封裝、架構或技術標準，例如 3奈米製程、CoWoS、EUV微影、混合鍵合。",
    "product": "可出貨的產品、零組件、設備或原物料，例如 HBM4、DDR5、High-NA EUV機台、矽晶圓、六氟化鎢、氦氣。",
    "event": "具名且具體的事件，例如地震停產、出口管制、擴產計畫、併購案、斷供。只有日期或季度（如「第四季」）不是事件。",
    "location": "國家、地區或廠區，例如台灣、美國亞利桑那州、平澤廠。",
}

RELATION_TYPES = [
    "SUPPLIES_TO",
    "DEPENDS_ON",
    "PRODUCES",
    "COMPETES_WITH",
    "INVESTS_IN",
    "LOCATED_IN",
    "CAUSES",
    "MITIGATES",
]

RELATION_TYPE_DEFINITIONS = {
    "SUPPLIES_TO": "A 供應產品、設備、材料或代工服務給 B。",
    "DEPENDS_ON": "A 的營運、產品或技術依賴 B。",
    "PRODUCES": "A 公司生產、開發或推出 B 產品/技術。",
    "COMPETES_WITH": "A 與 B 在同一市場競爭。",
    "INVESTS_IN": "A 投資、併購、入股或在 B 設廠擴產。",
    "LOCATED_IN": "A 公司或產線位於 B 地點。",
    "CAUSES": "A 事件導致 B 結果或事件。",
    "MITIGATES": "A 緩解了 B 的風險或壓力。",
}

# 舊版（LightRAG 內建泛用 prompt）產生的類型 → 新 schema 類型。
# 對不到的類型（person、data、content、concept、unknown…）視為 schema 外的雜訊。
LEGACY_TYPE_MAP = {
    "organization": "company",
    "artifact": "product",
    "naturalobject": "product",
    "location": "location",
}


def relation_types_of(keywords: str) -> list[str]:
    """keywords 中出現的所有關係類型（依 RELATION_TYPES 順序）。

    同一對實體在不同 chunk 可能被抽出不同關係（例如既競爭又供應），合併後會有多個。
    """
    tokens = {t.strip().upper() for t in (keywords or "").replace("，", ",").split(",") if t.strip()}
    return [rt for rt in RELATION_TYPES if rt in tokens]


def relation_type_of(keywords: str) -> str | None:
    """keywords 中的主要關係類型（多個時取 RELATION_TYPES 順序中的第一個）；沒有則回傳 None。"""
    types = relation_types_of(keywords)
    return types[0] if types else None
