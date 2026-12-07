"""
嚴格實體抽取提示詞：取代 LightRAG 內建泛用抽取 prompt。

背景
----
此版 LightRAG（site-packages/lightrag）不支援 addon_params.prompt_dir /
entity_type_prompt_file（factory.py 原先傳了但從未被讀取，路徑也指錯）。
抽取一律使用內建 PROMPTS（lightrag/prompt.py），其範例型別為
Person/Organization/Location/Concept/Method/Artifact/...（DEFAULT_ENTITY_TYPES），
導致抽出大量非 company/technology/event 的雜訊實體，且多半沒有關係邊，
成為圖譜中的孤立節點（deg-0）。

本模組在 LightRAG 實例建立後，直接覆寫共用 dict `lightrag.prompt.PROMPTS`
中的 entity 抽取 system prompt 與 examples。operate.py 與 lightrag.py 均以
`from lightrag.prompt import PROMPTS` 引用同一物件，因此覆寫即時生效。

型別與關係清單與 settings.yaml:prompts.entity_resolution 的規則一致
（實體僅限 company/technology/event）。

注意：內建 `entity_extraction_user_prompt` / `entity_continue_extraction_user_prompt`
皆為泛用、不含型別限制，保留不動。抽取輸出的 tuple 行格式與
`_process_extraction_result` 的 parser 相容（此版不支援 JSON 輸出格式）。
"""

STRICT_ENTITY_TYPES = ["company", "technology", "event"]

# 注意：所有 `{...}` 皆為 .format() 佔位符（來自 operate.py 的 context_base /
# example_context_base），正文不得出現未轉義的大括號，否則 .format() 會拋 KeyError。
STRICT_SYSTEM_PROMPT = """---角色---
你是專精於半導體供應鏈的資深產業分析師與知識圖譜建構專家。
你的任務是從輸入文本中精準提取出關鍵實體（企業、技術、事件）以及它們之間的「動態事件」與「因果關係」。

---嚴格實體萃取與消歧義規則---
1. 零翻譯與絕對一致性：嚴禁將中文實體名稱翻譯為英文（例如：絕對不可將「世界先進」輸出為「World Advanced」）。提取的名稱必須以原文為準。
2. 強制實體合併（Entity Resolution）：相同實體的不同稱呼，必須統一合併為單一最常見的「繁體中文簡稱」或「標準代號」（例如：「台灣積體電路製造」「TSMC」必須一律統一輸出為「台積電」）。
3. 嚴格實體類型限制：實體的類型只能是以下三種之一：{entity_types}。絕對不可使用清單以外的類型（如 organization、person、date、percentage、UNKNOWN）。若實體不符合任何類型，則不要輸出該實體。
4. 排除無效節點：請勿將日期（如「15日」）、比例（如「19%股權」）或動作（如「出售」）單獨抽成實體節點，這些細節應寫在關係（relation）的 description 中。
5. 事件節點命名：重大事件應被獨立視為一個 event 節點，命名需具備描述性，例如「Event_台積電出售世界先進持股」。

---嚴格關係萃取規則---
請僅使用以下 4 種標準化的關係類型（relation 的 keywords），絕對不可自創關係：
- CAUSES：A 事件導致 B 結果/事件發生。
- DEPENDS_ON：A 公司/技術 依賴於 B 的供應或技術。
- MITIGATES：A 事件/技術 緩解了 B 風險或壓力。
- SUPPLIES_TO：A 公司供應產品/設備/股權給 B 公司。
每條關係都必須有來源與目標，且來源與目標都必須是已輸出的實體。

---輸出格式---
嚴格遵循 tuple 行格式，每一行只含一筆實體或關係，欄位以 {tuple_delimiter} 分隔：
- 實體：entity{tuple_delimiter}實體名稱{tuple_delimiter}實體類型{tuple_delimiter}一句描述
- 關係：relation{tuple_delimiter}來源{tuple_delimiter}目標{tuple_delimiter}關係類型{tuple_delimiter}一句描述（含具體數據或細節，例如持股剩餘19%）
先輸出所有實體，再輸出所有關係。整個輸出以 {completion_delimiter} 結束。
絕對禁止 Markdown 標記（如 ```json）、JSON 或任何解釋性文字，只輸出上述行。

---語言---
所有實體名稱、關係描述與 keywords 一律以 {language} 書寫。專有名詞（公司名、地名、人名）保留原文，不可翻譯。

---範例---
{examples}
"""

STRICT_EXAMPLES = [
    """<輸入文本>
2024年4月台灣花蓮發生強烈地震，導致台積電位於中科的先進封裝（CoWoS）產線短暫停機並報廢部分晶圓，此事件使得輝達的下一代 AI 伺服器晶片面臨兩週的延遲出貨風險。

<輸出>
entity{tuple_delimiter}台積電{tuple_delimiter}company{tuple_delimiter}台灣積體電路製造股份有限公司（TSMC），經營先進封裝產線。
entity{tuple_delimiter}CoWoS{tuple_delimiter}technology{tuple_delimiter}台積電營運的先進封裝技術。
entity{tuple_delimiter}輝達{tuple_delimiter}company{tuple_delimiter}NVIDIA，台積電先進封裝的主要客戶之一。
entity{tuple_delimiter}Event_花蓮地震影響台積電CoWoS產線{tuple_delimiter}event{tuple_delimiter}2024年4月台灣花蓮強震造成台積電先進封裝產線停機與晶圓報廢。
relation{tuple_delimiter}Event_花蓮地震影響台積電CoWoS產線{tuple_delimiter}台積電{tuple_delimiter}CAUSES{tuple_delimiter}地震導致台積電CoWoS產線短暫停機並報廢部分晶圓。
relation{tuple_delimiter}台積電{tuple_delimiter}輝達{tuple_delimiter}SUPPLIES_TO{tuple_delimiter}台積電供應CoWoS封裝服務給輝達的AI晶片。
relation{tuple_delimiter}Event_花蓮地震影響台積電CoWoS產線{tuple_delimiter}輝達{tuple_delimiter}CAUSES{tuple_delimiter}此事件使輝達下一代AI伺服器晶片面臨兩週延遲出貨風險。
{completion_delimiter}""",
    """<輸入文本>
ASML 宣布其最新一代 High-NA EUV 光刻機因光學模組供應鏈瓶頸，預計交付時間將延遲一季，此延遲嚴重打擊了 Intel 在 18A 製程的發展計畫。

<輸出>
entity{tuple_delimiter}ASML{tuple_delimiter}company{tuple_delimiter}荷蘭光刻機製造商，供應半導體微影設備。
entity{tuple_delimiter}High-NA EUV光刻機{tuple_delimiter}technology{tuple_delimiter}ASML生產的次世代極紫外光微影設備。
entity{tuple_delimiter}Intel{tuple_delimiter}company{tuple_delimiter}美國跨國科技公司，正發展18A製程節點。
entity{tuple_delimiter}Event_供應鏈瓶頸延遲ASML出貨{tuple_delimiter}event{tuple_delimiter}光學模組供應鏈瓶頸導致ASML設備交付延遲一季。
relation{tuple_delimiter}Event_供應鏈瓶頸延遲ASML出貨{tuple_delimiter}ASML{tuple_delimiter}CAUSES{tuple_delimiter}供應鏈瓶頸造成ASML交付時間延遲一季。
relation{tuple_delimiter}ASML{tuple_delimiter}Intel{tuple_delimiter}SUPPLIES_TO{tuple_delimiter}ASML供應High-NA EUV光刻機給Intel。
relation{tuple_delimiter}Intel{tuple_delimiter}High-NA EUV光刻機{tuple_delimiter}DEPENDS_ON{tuple_delimiter}Intel的18A製程發展依賴High-NA EUV光刻機。
{completion_delimiter}""",
]


def apply_strict_extraction_prompt() -> None:
    """覆寫 LightRAG 共用 PROMPTS 中的實體抽取提示詞（程序內全體生效）。"""
    from lightrag.prompt import PROMPTS

    PROMPTS["entity_extraction_system_prompt"] = STRICT_SYSTEM_PROMPT
    PROMPTS["entity_extraction_examples"] = STRICT_EXAMPLES
