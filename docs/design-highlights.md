# 設計亮點與取捨

本文件整理專案中值得說明的設計決策：每項都寫明「解決什麼問題、怎麼做、為什麼這樣做」，並附上程式位置與實測數據。審查或修改專案時持續更新。

最後更新：2026-12-10

> **關於文中的數字**：圖譜數據會隨語料成長而改變，每個數字都標註量測日期與當時的資料規模。
> 重新量測：`uv run python -m src.tasks.graph_audit`（唯讀，不呼叫 LLM）；關係方向統計與 `/graph/export` 使用相同邏輯。
> 2026-12-10 的基準：語料 257 篇（全部已索引）、圖譜 1844 節點／2008 邊。

---

## 一、可信度：答案必須能被驗證

### 1. 引用驗證（防幻覺）

- **問題**：一般 RAG 會附上引用，但無法保證引用真的存在。（本專案驗證的是「來源存在於語料」，尚未驗證「該句由該來源支持」，列為已知限制。）
- **做法**：[search_service.py](../src/services/search_service.py) 對 LLM 的每個回答做多層檢查，任何一層不過就清除該查詢的快取並重新生成：
  1. 必須有 References 區塊。
  2. 內文不可出現非數字引用，例如 `[美光]` 這種無法對應任何來源的標記。
  3. 內文的每個 `[n]` 都必須在 References 中有對應條目（防止句子默默失去來源）。
  4. 每個條目的網址都必須存在於已擷取的語料 `processed_docs.jsonl` 中。
- **細節**：
  - 合併式與範圍式引用 `[1, 2]`、`[1-3]`、`[1, 3-5]` 會先展開成 `[1][2][3]…` 再逐一驗證。範圍若直接放行，等於讓未驗證的引用過關；若當成非數字標記，會把正確回答整份拒掉。
  - References 條目先抽出 URL 再比對：模型偶爾在 URL 後加句號、寫成 Markdown 連結 `[標題](URL)` 或在 URL 後補標題，舊版一律判成幻覺。比對本身仍要求與語料 URL 完全相等，標準沒有放寬（刻意不做標題比對：模型看到的參考清單只有 URL，標題截斷後還可能重複）。
  - `[2026]`、`[Q4]` 這類非引用方括號仍會被拒（無法與引用可靠區分），改由提示詞要求方括號只用於引用。
  - LLM 服務錯誤（配額、過載）回 502，與「回答沒有有效引用」的 500 分開。只要任一輪遇到服務錯誤且最後沒有通過驗證的回答就回 502：舊版只看最後一輪，「第 1 輪 429、第 2 輪缺引用」會回 500 叫使用者改問題，方向完全錯誤。
  - 語料為空時直接回 503，不白打 LLM。
- **亮點**：寧可拒答，也不回傳可能錯誤的內容。這是在系統層面強制可信度，而不是只靠 prompt 要求。

### 2. 只清除失敗查詢的快取

- [cache_manager.py](../src/indexer/cache_manager.py) 只刪除 `query`、`keywords` 兩類、且原始 prompt 與該查詢完全相同的快取。
- `extract`、`summary` 快取含新聞原文的抽取結果，絕不可因為一次查詢失敗而被清掉，否則重建時要重打 LLM。

### 2-1. 回答長度用提示詞控制，不硬截斷

- **問題**：前端原本有「字數上限 (Max Tokens)」和「溫度」兩個控制項，但都沒接到後端。直接把字數上限對應到 Gemini 的 `max_output_tokens` 會在句子中間切斷回答，切到 `[n]` 引用或參考段落時，上面的引用驗證會判定失敗並重試，設得越小越容易白白消耗配額。
- **做法**：改成「回答長度」選項，對應 LightRAG 原生的 `response_type`（`Single Paragraph` / `Bullet Points` / `Multiple Paragraphs`）。它寫進回答提示詞，由 LLM 自己控制篇幅，引用不會被切掉；它也在查詢快取鍵裡，不同長度各自快取。
- **溫度**：用 `QueryParam.model_func` 逐次覆寫生成參數，包在 LightRAG 已套用 `max_async` 限流的 `llm_model_func` 外層，並發上限照樣有效。
- **取捨**：查詢快取鍵不含溫度，同一題換溫度重問會直接回傳快取。這是刻意的選擇：溫度只影響新問題，換來不必為了溫度清快取、多打 LLM。

---

## 二、資料正確性：圖譜要忠於原文

### 3. 還原 LightRAG 遺失的關係方向（實測 34% 的邊方向相反）

- **問題**：LightRAG 1.4 用無向圖存關係，合併邊時還會把兩端依字串大小排序（`operate.py`：`if src_id > tgt_id: swap`）。圖檔中的 source/target 只是字母順序。對「供應鏈因果圖譜」來說，`台積電 SUPPLIES_TO 輝達` 的方向就是資訊本身。
- **做法**：[relation_direction.py](../src/indexer/relation_direction.py)
  - LLM 的原始抽取輸出仍保留方向，且存在 LightRAG 的抽取快取中。
  - 用 LightRAG **自己的 parser** 重新解析這些輸出，名稱清理規則與建圖時完全一致。
  - 用 normalizer 的同一套規則（別名表、大小寫、公司字尾）把舊名稱對應到現存節點。
  - 依「關係類型 + 方向」多數決；`COMPETES_WITH` 是對稱關係，不判定方向；兩個方向票數相同時視為未知，不亂猜。
- **成果（2026-12-10 量測；語料 257 篇、1844 節點／2008 邊）**：

| 項目 | 數量 |
|---|---|
| 還原方向的動態關係 | 1919 / 2008 |
| 對稱關係（正確地不給方向） | 80 |
| 真正無法判定 | 9 |
| 修正前方向儲存相反 | **654（占已定向的 34%，占全部的 33%）** |

- **取捨**：
  - 不需重新抽取：既有 workspace 立即適用，零 LLM 配額成本。
  - 解析結果依快取 key 增量記憶，圖譜匯出約 0.3–0.7 秒（2026-12-10 實測 0.6 秒；伺服器啟動後第一次匯出要解析整份抽取快取，較慢）。
  - 代價是依賴抽取快取。用 `--drop-cache` 重建沒問題（重新抽取會寫回快取），但只刪快取、不重新抽取，就會失去方向。
- **驗證**（2026-12-09，同一份圖譜）：「X 生產 Y」關係中，修正後來源是公司的案例比修正前多 72 筆，與語意一致。

### 4. 抽取 schema 單一真實來源 + 合規率量測

- [schema.py](../src/indexer/schema.py) 是型別與關係定義的唯一來源，提示詞、正規化、稽核、匯出都從這裡取值。
- **關係 keywords 採「關係類型,主題詞…」格式**：LightRAG 會拿 keywords 做向量檢索，只放關係代號會讓檢索失去主題資訊。
  - LightRAG 合併邊時會把 keywords 排序，所以讀取一律掃描全部詞（`relation_types_of`），不假設型別排在第一個。
- **成果（[graph-audit](graph-audit/)；舊版為 `before.json`，新版為 2026-12-10 稽核）**：

| 指標 | 舊版泛用 prompt | 嚴格 prompt 重建後 |
|---|---|---|
| 實體類型合規率 | 7.3% | 99.1% |
| 關係類型合規率 | 0% | 100% |

### 5. 抽取後正規化：保守、可預覽

- [normalizer.py](../src/indexer/normalizer.py) 在抽取後合併別名與變體，例如「三星／Samsung／三星電子」、「應用材料公司→應用材料」。
- 刪除非實體後，**只清掉「因此才變孤立」的節點**。原本就孤立的合法實體保留，舊版會刪掉所有孤立節點，連合法實體一起誤刪。
- CLI 預設 dry-run，要加 `--apply` 才會寫入；`--prune` 需明確要求。

### 6. 共現過濾的誤判控制

- [pipeline.py](../src/ingestion/pipeline.py) 只收錄同時提到至少 2 個 seed 實體的新聞，並處理中文斷詞的常見陷阱：
  - **短中文名**（≤2 字，如「全新」「光環」）同時是常用詞：只在文章另有強實體或半導體領域詞時才算數。
  - **歧義名單**：與地名、通用術語同形的公司簡稱一律不計入。
  - **英數名稱以字界比對**：避免 `arm` 命中 `farm`。
  - **被包含的名稱不重複計算**：「台積」被「台積電」包含時只算一個。

---

## 三、可靠性：中斷、配額、重啟都不掉資料

### 7. Checkpoint 只在資料真正送進索引後才寫

- [ingest.py](../src/tasks/ingest.py)：過濾階段不寫任何狀態；LightRAG 提交成功後**立刻** commit `processed_docs.jsonl` 與 `seen_urls.txt`。
- commit 必須排在續傳與正規化之前，因為後兩者可能失敗。曾經排在它們之後，續傳一失敗，文件已進索引卻不在引用語料中，引用這些文件的回答會全部驗證失敗。
- 兩個檔案都以 URL 去重，重複執行是冪等的。

### 8. 配額耗盡的續傳

- 每次觸發擷取都會跑續傳，即使沒有新文件也會把 pending、failed、processing 的文件重新排隊（`resume_stuck_docs`）。Gemini free tier 撞到 429 後，隔天再觸發一次即可續跑。
- LightRAG 1.4.16 每次收到重複內容都會新增一筆 `dup-*` failed 紀錄，id 每次不同、會無限累積，讓「還有失敗文件」的判斷失真。專案會主動清除這些紀錄（`purge_duplicate_markers`）。

### 9. 嵌入模型綁定 workspace

- [factory.py](../src/indexer/factory.py) 把建立時的嵌入模型（provider、model、維度）記在 `embedding_meta.json`，設定不符就拒絕啟動。
- nano-vectordb 只在維度不同時報錯；換成同維度的其他模型會默默混用新舊向量，檢索失準卻不報錯。
- 已有向量卻沒有紀錄時同樣拒絕啟動。舊版會「假設就是目前設定」並寫入紀錄，之後再也偵測不到混用，等於在檢查最需要的時候自己放行。

### 10. 整批重建的安全措施

- [reindex_workspace.py](../src/tasks/reindex_workspace.py)：
  - `--fresh` 清空前先完整備份到 `.staging/`；語料為空時中止，不清空 workspace。
  - 不帶 `--fresh` 絕不清空：中斷後重跑不會刪掉前一天的進度。
  - 保留抽取快取，未變更的 chunk 不再呼叫 LLM。
- 嵌入從 Gemini 改用本機 Ollama：Gemini 嵌入免費額度每日 1000 次，整批重建約需 5 天。

### 11. 其他耐久性細節

- **JSONL 黏行修復**（[jsonl_repair.py](../src/ingestion/jsonl_repair.py)）：寫入前補換行、寫入後驗證並自動修復，讀取端也能拆解黏在一起的行。
- **Job 狀態持久化**（[job_service.py](../src/services/job_service.py)）：以先寫暫存檔再取代的方式原子寫入；重啟時把執行中的 job 標記為「interrupted by restart」，不會永遠顯示執行中。
  - 背景 task 由服務自行持有參考：event loop 只持有弱參考，未保存的 task 可能在執行中被回收。
  - 超過保留上限時只清已結束的工作。舊版直接刪最舊的，排隊或執行中的工作也會被刪掉，前端輪詢狀態就拿到 404。
  - 等待前一個擷取完成時狀態顯示「排隊中」（舊版只改 stage，前端仍顯示執行中）。
- **管理覆寫區分 `null` 與 `[]`**（[overrides.py](../src/config/overrides.py)）：`null` 表示沿用 settings.yaml，`[]` 表示使用者明確停用，兩者語意不同、不可混用。
- **DuckDB 連線用完即關**（[duckdb_impl.py](../src/query/duckdb_impl.py)）：DuckDB 的檔案鎖在連線存活期間跨行程獨佔。舊版靠函式結束後的 GC 釋放，圖譜匯出還會在解析 GraphML 的數秒間一直佔著，這段時間另一個行程（`ontology_loader`、`graph_audit`）打不開資料庫。現在一律用 `with` 明確關閉，只在真正讀寫時持有。
- **同批次去重**（[pipeline.py](../src/ingestion/pipeline.py)）：多個 RSS 來源常轉載同一篇。舊版只比對 `seen_urls`，但它要到 commit 才會更新，所以同一批次的重複 URL 會全部送進 LightRAG，也全部寫進 JSONL（修正前實測語料 271 行、只有 257 個唯一 URL；2026-12-10 已是 257 行、無重複）。現在過濾端和寫入端都會逐筆去重。

---

## 四、安全性

### 12. 預設安全（secure by default）

- [security.py](../src/api/security.py)：
  - 未設定 `APP_ENV` 時視為正式環境：Swagger 隱藏，CORS 只允許白名單。只有明確的 `development` 才全開。
  - 會修改圖譜或設定、會觸發擷取（大量耗用 LLM 配額）的端點需要 `X-Admin-Token`，以固定時間比較（`secrets.compare_digest`）防時序攻擊。問答 `/search` 與唯讀端點不需權杖，因此對外部署時要在反向代理層限流（見 README）。
  - 非開發環境若忘了設定 token，這些端點一律拒絕，而不是變成任何人都能刪圖譜。
  - 前端遇到 401 會詢問權杖，存在 sessionStorage（關閉分頁即清除），不寫進程式或網址。
- **錯誤訊息收斂**：例外細節（路徑、SQL）只寫進日誌。可由使用者修正的錯誤（實體不存在、名稱衝突）才回傳原因。
  - 背景擷取失敗也一樣（[errors.py](../src/utils/errors.py)）：舊版把 `str(e)` 存進 job 紀錄，而查詢 job 狀態不需驗證，任何人都看得到內部例外。現在已知原因（Ollama、配額、過載、模型名稱）照樣給可行動的提示，其他只回傳例外類型與 `job_id`，細節到日誌查。

### 13. 前端 XSS 防護

- 新聞標題與網址來自外部來源（RSS、使用者上傳的 CSV）。
- [chat-view.js](../src/api/static/js/views/chat-view.js) 在 DOMPurify **之後**才拼接引用連結，因此另外做 HTML 跳脫，並只放行 `http(s)` 網址（`safeUrl`）。
- 取代內容時用函式而不是字串，避免標題中的 `$&` 被當成特殊樣式展開。
- 3D 圖譜的節點標籤以 innerHTML 呈現，名稱來自 LLM 的抽取結果，同樣做跳脫。

### 14. 其他

- DuckDB 查詢全面參數化，並跳脫 LIKE 萬用字元。
- 上傳 CSV 限制大小與編碼，並驗證必要欄位：欄名去除空白後，**檢查與取值用同一組名稱**，避免檢查通過卻讀不到值。
- 外部傳入的 `X-Correlation-ID` 只接受安全字元，防止以換行偽造日誌行。

### 15. 前端套件供應鏈

- **固定版本 + SRI**：CDN 上的第三方套件一律寫死版本並加 `integrity`。實測發現不帶版本的 marked 網址回傳的是 v15.0.12，因為 v16 起已經沒有 `marked.min.js`；CDN 會悄悄退回舊版，哪天換了檔案結構頁面就無聲壞掉。
- **Tailwind 改由同源提供**（[vendor/](../src/api/static/vendor/)）：Play CDN 不回 CORS 標頭，加 SRI 反而會被瀏覽器擋下，所以固定 v3.4.17 放進 repo，並以 `.gitattributes` 關閉換行轉換保持逐位元組一致。順帶讓內網、連不到 CDN 的環境也能載入樣式。
- **取捨**：沒有引入建置流程（Tailwind CLI、bundler）。代價是 Play CDN 的「不適合正式環境」警告仍在，且 `three` 必須另外載入一份給全域 `THREE` 使用，console 會有「Multiple instances of Three.js」警告；兩者都要改成 ES module 加建置流程才能消除，目前規模不划算。

---

## 五、可維運性

- **請求追蹤**：每行日誌都帶 correlation ID；背景擷取沿用觸發請求的 ID，可以從一次 API 呼叫追到整個擷取流程。
- **錯誤訊息指向真正的原因**（[search_service.py](../src/services/search_service.py)、[errors.py](../src/utils/errors.py)）：LightRAG 的 `aquery` 會吞掉例外、只回傳 None，所以舊版不論什麼錯都說「LLM 過載或配額用盡」，連本機 Ollama 嵌入服務沒開也是這句，會讓人查錯方向。現在改呼叫 `aquery_llm` 取得原始錯誤，分成 Ollama 連不上、配額用盡（429）、過載（503）、模型名稱錯誤（404）四種提示。背景擷取的失敗原因也用同一套分類。
- **設定值必須真的傳到程式裡**（[factory.py](../src/indexer/factory.py)）：舊版把 `timeout_seconds`、`cosine_threshold` 寫進 `os.environ`，但 LightRAG 的 dataclass 預設值在 import 時就讀定，而 lightrag 一律比 settings 先載入，所以設定檔寫 3000 秒，實際一直是 180 秒（日誌 `Timeouts: Func: 180s`；2026-12-08 有 chunk 因此逾時失敗），門檻寫 0.5 實際是 0.2。現在全部從建構子明確傳入並以測試鎖住，環境變數匯出整段刪除。修正時把 timeout 改為 600（3000 秒在 `max_async=1` 下會讓一個卡住的呼叫擋住整條擷取 100 分鐘），門檻維持實際生效過的 0.2，避免修 bug 順便改變檢索行為。
- **測試不依賴外部服務**（[tests/](../tests/)）：153 個測試（2026-12-13，含 TestClient 路由測試：權杖 401/403、請求驗證、實體編輯 schema 限制、上傳檢查）全部用假物件取代 LightRAG、LLM 與語料，CI 不需要 API key 或 Ollama。重點放在最容易靜默出錯、過去只靠註解保證的邏輯：引用驗證的每一種拒絕情況、錯誤分類（例如 `1503 ms` 不可被當成 503）、共現過濾的誤判規則、commit 必須早於續傳、查詢失敗只清 `query`/`keywords` 快取、管理覆寫的 `null` 與 `[]` 語意。新增測試時用「換回舊版程式，測試必須失敗」反向確認測試真的抓得到問題（實測：擷取工作清除與排隊狀態的舊版程式各有 1 個測試失敗；把 commit 移到續傳之後，順序測試失敗）。
- **配額噪音過濾**（[logger.py](../src/utils/logger.py)）：LightRAG 在配額耗盡時會大量重試並洗版，只過濾這類訊息，其他錯誤照常保留。
- **設定打錯字會被指出來**（[settings.py](../src/config/settings.py)）：Pydantic 會靜默忽略多餘的鍵。曾經 `settings.yaml` 把 `lightrag:` 拼成 `rightrag:`，因為預設值剛好相同而沒被發現，改了路徑卻不會生效。現在載入時會逐層比對 model，對不存在的鍵發出警告。
- **資料授權與可重現性分開處理**（[ontology_loader.py](../src/ingestion/ontology_loader.py)）：完整產業本體整理自第三方平台，其條款未授權轉載，所以不進版控；repo 改附一份自行整理、分類自訂的小型範例，載入時有完整檔就用完整檔，否則退回範例。clone 下來的人不必準備資料就能跑起來，也不會散布沒有權利散布的內容。
- **降級要讓使用者看得出來**（[graph_service.py](../src/services/graph_service.py)）：GraphML 由擷取中的 LightRAG 直接覆寫，匯出撞上時會讀到半個檔案；舊版整個匯出回 500。關係方向還原失敗更隱蔽：回 200、只記一行 log，圖上所有動態關係默默變成無方向。現在先重讀數次，仍失敗就回傳靜態本體，兩種情況都在回應的 `warnings` 標明，前端跳提示。
- **健康檢查區分「壞掉」和「缺東西」**（[health.py](../src/api/health.py)）：只有索引未初始化回 503；Ollama 沒開或語料為空回 200 + `degraded`，因為重啟容器解決不了，不該讓 healthcheck 判定失敗。不探測雲端 LLM，避免健康檢查消耗配額。
- **唯讀稽核工具**（[graph_audit.py](../src/tasks/graph_audit.py)）：不初始化 LightRAG、不呼叫 LLM，就能量測 schema 合規率、孤立節點、重複實體與語料覆蓋率，並輸出 JSON 供前後比較。
- **Docker**：
  - 依 `uv.lock` 以 `--frozen` 安裝；虛擬環境放在 `/opt/venv`，避免被 bind-mount 蓋掉。
  - Ollama 位址以 `LLM_HOST`、`EMBEDDING_HOST` 環境變數覆寫，不必改 yaml。
  - 設定錯誤時最多重試 3 次，不會無限重啟洗版。
  - uv 映像檔固定版本（0.11.15），與本機一致，建置可重現。
  - **乾淨環境實測抓出的隱性相依**：LightRAG 的 ollama 模組在 import 時才用 pipmaster 動態安裝 `ollama`，不在其相依清單中。本機 venv 早已被動態裝過，所以從沒出錯；但 uv 建立的容器 venv 沒有 pip，服務直接起不來。已在 `pyproject.toml` 明確宣告。這正是「只在開發機上測過」的典型盲點，也是容器化測試的價值。
  - **企業 TLS 檢查相容**：`docker/certs/` 放入的根憑證（如 Zscaler）會加入系統信任清單，並以 `SSL_CERT_FILE` / `REQUESTS_CA_BUNDLE` 讓 uv、httpx 改用系統清單。憑證檔已 gitignore；資料夾為空時行為不變。
  - 2026-12-09 實測：映像檔建置成功，容器內連主機 Ollama 嵌入、呼叫 Gemini 回答，引用驗證一次通過（約 11 秒）。
- **孤立節點分析**（[isolated-nodes.md](graph-audit/isolated-nodes.md)）：約 24% 的節點是孤立節點（2026-12-10：1844 個中 439 個），全部被追溯到原始抽取輸出，確認是 schema 表達力的限制，而不是程式錯誤，並記錄了改善選項。
