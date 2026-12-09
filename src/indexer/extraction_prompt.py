"""
供應鏈實體抽取提示詞：取代 LightRAG 內建泛用抽取 prompt。

背景
----
此版 LightRAG（site-packages/lightrag）不支援 addon_params.prompt_dir /
entity_type_prompt_file，抽取一律使用內建 PROMPTS（lightrag/prompt.py），
其範例型別為 Person/Organization/Location/Concept/Method/Artifact/...，
導致抽出大量媒體名稱、日期、數字等雜訊節點，同一家公司也常以中英文名稱拆成多個節點。

本模組在 LightRAG 實例建立後，直接覆寫共用 dict `lightrag.prompt.PROMPTS`
中的 entity 抽取 system prompt 與 examples。operate.py 與 lightrag.py 均以
`from lightrag.prompt import PROMPTS` 引用同一物件，因此覆寫即時生效。

類型與關係定義來自 src/indexer/schema.py（單一真實來源）。
prompt 無法保證 LLM 百分之百遵守，抽取後由 src/indexer/normalizer.py 做別名合併與類型修正，
並以 src/tasks/graph_audit.py 量測合規率。

注意：內建 `entity_extraction_user_prompt` / `entity_continue_extraction_user_prompt`
皆為泛用、不含型別限制，保留不動。抽取輸出的 tuple 行格式與
`_process_extraction_result` 的 parser 相容（此版不支援 JSON 輸出格式）。
"""

from src.indexer.schema import (
    ENTITY_TYPE_DEFINITIONS,
    ENTITY_TYPES,
    RELATION_TYPE_DEFINITIONS,
    RELATION_TYPES,
)

# 舊名稱保留給既有 import 使用
STRICT_ENTITY_TYPES = ENTITY_TYPES

_ENTITY_RULES = "\n".join(f"- {t}：{d}" for t, d in ENTITY_TYPE_DEFINITIONS.items())
_RELATION_RULES = "\n".join(f"- {t}：{d}" for t, d in RELATION_TYPE_DEFINITIONS.items())

# 注意：所有 `{...}` 皆為 .format() 佔位符（來自 operate.py 的 context_base /
# example_context_base），正文不得出現未轉義的大括號，否則 .format() 會拋 KeyError。
# 因此類型/關係定義以字串串接插入，不使用 f-string。
STRICT_SYSTEM_PROMPT = (
    """---角色---
你是專精於半導體供應鏈的資深產業分析師與知識圖譜建構專家。
你的任務是從輸入文本中精準提取供應鏈相關的實體，以及它們之間的供應、依賴、競爭、投資與因果關係。

---實體類型（只能使用以下類型：{entity_types}）---
"""
    + _ENTITY_RULES
    + """

---實體萃取規則---
1. 名稱一致：同一實體只用一個名稱。台灣與中文媒體慣用的繁體中文簡稱優先（台積電、三星電子、SK海力士、美光、英特爾、艾司摩爾、輝達）；沒有通用中文名稱的外商保留原文（如 Rapidus）。不可把中文名稱翻譯成英文。
2. 不抽成節點：人物、媒體與資料來源（如經濟日報、路透社）、日期與季度（如「第四季」「12月18日」）、數字與比例（如「19%股權」）、泛用概念（如「市場需求」「記憶體市場」）。這些細節寫進關係描述。
3. 事件命名：event 名稱以「Event_」開頭並具描述性，例如「Event_台積電出售世界先進持股」。
4. 不確定類型時寧可不抽，不要使用清單以外的類型（如 organization、person、concept、UNKNOWN）。

---關係類型（只能使用以下類型）---
"""
    + _RELATION_RULES
    + """

---關係萃取規則---
1. 每條關係的來源與目標都必須是已輸出的實體。
2. 關係的 keywords 欄位格式固定為「關係類型,主題詞1,主題詞2」：第一個詞必須是上列關係類型之一，其後接 1～3 個描述該關係主題的詞（例如 SUPPLIES_TO,CoWoS封裝,AI晶片）。
3. 關係描述要包含具體數據或細節（金額、比例、時間點）。

---輸出格式---
嚴格遵循 tuple 行格式，每一行只含一筆實體或關係，欄位以 {tuple_delimiter} 分隔：
- 實體：entity{tuple_delimiter}實體名稱{tuple_delimiter}實體類型{tuple_delimiter}一句描述
- 關係：relation{tuple_delimiter}來源{tuple_delimiter}目標{tuple_delimiter}關係類型,主題詞{tuple_delimiter}一句描述
先輸出所有實體，再輸出所有關係。整個輸出以 {completion_delimiter} 結束。
絕對禁止 Markdown 標記、JSON 或任何解釋性文字，只輸出上述行。

---語言---
實體描述、關係描述與主題詞一律以 {language} 書寫。

---範例---
{examples}
"""
)

STRICT_EXAMPLES = [
    """<輸入文本>
2024年4月台灣花蓮發生強烈地震，導致台積電位於中科的先進封裝（CoWoS）產線短暫停機並報廢部分晶圓，此事件使得輝達的下一代 AI 伺服器晶片面臨兩週的交貨延遲。經濟日報指出，第二季營收恐受影響約3%。

<輸出>
entity{tuple_delimiter}台積電{tuple_delimiter}company{tuple_delimiter}台灣晶圓代工龍頭，於中科經營CoWoS先進封裝產線。
entity{tuple_delimiter}CoWoS{tuple_delimiter}technology{tuple_delimiter}台積電的2.5D先進封裝技術，用於AI加速晶片。
entity{tuple_delimiter}輝達{tuple_delimiter}company{tuple_delimiter}NVIDIA，AI伺服器晶片設計公司，台積電先進封裝的主要客戶。
entity{tuple_delimiter}AI伺服器晶片{tuple_delimiter}product{tuple_delimiter}輝達下一代AI伺服器使用的加速晶片。
entity{tuple_delimiter}台中科學園區{tuple_delimiter}location{tuple_delimiter}台積電CoWoS產線所在的廠區。
entity{tuple_delimiter}Event_花蓮地震影響台積電CoWoS產線{tuple_delimiter}event{tuple_delimiter}2024年4月花蓮強震造成台積電中科先進封裝產線停機與晶圓報廢。
relation{tuple_delimiter}Event_花蓮地震影響台積電CoWoS產線{tuple_delimiter}台積電{tuple_delimiter}CAUSES,產線停機,晶圓報廢{tuple_delimiter}地震導致台積電CoWoS產線短暫停機並報廢部分晶圓，第二季營收恐受影響約3%。
relation{tuple_delimiter}台積電{tuple_delimiter}輝達{tuple_delimiter}SUPPLIES_TO,CoWoS封裝,AI晶片{tuple_delimiter}台積電為輝達的AI伺服器晶片提供CoWoS封裝服務。
relation{tuple_delimiter}輝達{tuple_delimiter}CoWoS{tuple_delimiter}DEPENDS_ON,先進封裝產能{tuple_delimiter}輝達AI伺服器晶片的量產依賴CoWoS封裝產能。
relation{tuple_delimiter}Event_花蓮地震影響台積電CoWoS產線{tuple_delimiter}AI伺服器晶片{tuple_delimiter}CAUSES,交貨延遲{tuple_delimiter}產線停機使輝達下一代AI伺服器晶片交貨延遲兩週。
relation{tuple_delimiter}台積電{tuple_delimiter}台中科學園區{tuple_delimiter}LOCATED_IN,先進封裝產線{tuple_delimiter}台積電的CoWoS產線位於中科。
{completion_delimiter}""",
    """<輸入文本>
ASML 宣布其最新一代 High-NA EUV 光刻機因光學模組供應鏈瓶頸，預計交付時間將延遲一季，此延遲嚴重打擊了 Intel 在 18A 製程的發展計畫。

<輸出>
entity{tuple_delimiter}艾司摩爾{tuple_delimiter}company{tuple_delimiter}ASML，荷蘭微影設備製造商。
entity{tuple_delimiter}High-NA EUV光刻機{tuple_delimiter}product{tuple_delimiter}艾司摩爾生產的次世代極紫外光微影設備。
entity{tuple_delimiter}英特爾{tuple_delimiter}company{tuple_delimiter}Intel，美國半導體公司，正發展18A製程。
entity{tuple_delimiter}18A製程{tuple_delimiter}technology{tuple_delimiter}英特爾的先進製程節點。
entity{tuple_delimiter}Event_光學模組瓶頸延遲艾司摩爾交機{tuple_delimiter}event{tuple_delimiter}光學模組供應鏈瓶頸導致High-NA EUV光刻機交付延遲一季。
relation{tuple_delimiter}艾司摩爾{tuple_delimiter}High-NA EUV光刻機{tuple_delimiter}PRODUCES,微影設備{tuple_delimiter}艾司摩爾生產High-NA EUV光刻機。
relation{tuple_delimiter}艾司摩爾{tuple_delimiter}英特爾{tuple_delimiter}SUPPLIES_TO,EUV設備{tuple_delimiter}艾司摩爾供應High-NA EUV光刻機給英特爾。
relation{tuple_delimiter}18A製程{tuple_delimiter}High-NA EUV光刻機{tuple_delimiter}DEPENDS_ON,先進微影{tuple_delimiter}英特爾18A製程的發展依賴High-NA EUV光刻機。
relation{tuple_delimiter}Event_光學模組瓶頸延遲艾司摩爾交機{tuple_delimiter}18A製程{tuple_delimiter}CAUSES,設備延遲,製程時程{tuple_delimiter}設備交付延遲一季，打擊英特爾18A製程的發展計畫。
{completion_delimiter}""",
    """<輸入文本>
美光宣布將投資新台幣3000億元擴建台中廠的HBM產線，與SK海力士搶攻輝達HBM4訂單。為降低地緣政治風險，美光同時在日本廣島建立第二供應來源。

<輸出>
entity{tuple_delimiter}美光{tuple_delimiter}company{tuple_delimiter}美國記憶體大廠，生產DRAM與HBM。
entity{tuple_delimiter}SK海力士{tuple_delimiter}company{tuple_delimiter}韓國記憶體大廠，HBM主要供應商之一。
entity{tuple_delimiter}輝達{tuple_delimiter}company{tuple_delimiter}AI加速晶片公司，HBM4的主要買家。
entity{tuple_delimiter}HBM4{tuple_delimiter}product{tuple_delimiter}第四代高頻寬記憶體，用於AI加速器。
entity{tuple_delimiter}台中廠{tuple_delimiter}location{tuple_delimiter}美光位於台灣台中的記憶體廠區。
entity{tuple_delimiter}日本廣島{tuple_delimiter}location{tuple_delimiter}美光在日本的生產據點。
entity{tuple_delimiter}Event_美光於日本廣島建立第二供應來源{tuple_delimiter}event{tuple_delimiter}美光為降低地緣政治風險，在日本廣島建立第二供應來源。
relation{tuple_delimiter}美光{tuple_delimiter}台中廠{tuple_delimiter}INVESTS_IN,擴產,HBM產線{tuple_delimiter}美光投資新台幣3000億元擴建台中廠HBM產線。
relation{tuple_delimiter}美光{tuple_delimiter}日本廣島{tuple_delimiter}LOCATED_IN,第二供應來源{tuple_delimiter}美光在日本廣島設有生產據點作為第二供應來源。
relation{tuple_delimiter}美光{tuple_delimiter}HBM4{tuple_delimiter}PRODUCES,高頻寬記憶體{tuple_delimiter}美光生產HBM4並爭取輝達訂單。
relation{tuple_delimiter}美光{tuple_delimiter}SK海力士{tuple_delimiter}COMPETES_WITH,HBM4訂單{tuple_delimiter}美光與SK海力士競爭輝達的HBM4訂單。
relation{tuple_delimiter}輝達{tuple_delimiter}HBM4{tuple_delimiter}DEPENDS_ON,記憶體供應{tuple_delimiter}輝達的AI加速器依賴HBM4供應。
relation{tuple_delimiter}Event_美光於日本廣島建立第二供應來源{tuple_delimiter}台中廠{tuple_delimiter}MITIGATES,地緣政治風險,產能集中{tuple_delimiter}廣島第二供應來源降低產能集中於台中廠的地緣政治風險。
{completion_delimiter}""",
]


def apply_strict_extraction_prompt() -> None:
    """覆寫 LightRAG 共用 PROMPTS 中的實體抽取提示詞（程序內全體生效）。"""
    from lightrag.prompt import PROMPTS

    PROMPTS["entity_extraction_system_prompt"] = STRICT_SYSTEM_PROMPT
    PROMPTS["entity_extraction_examples"] = STRICT_EXAMPLES
