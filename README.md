# Semi-GraphRAG

**半導體供應鏈因果知識圖譜 RAG 系統**：從新聞中抽取企業、技術與事件之間的因果關係，建成知識圖譜，並提供**引用經過驗證**的問答服務。

[![CI](https://github.com/willvc7/Semi-GraphRAG/actions/workflows/ci.yml/badge.svg)](https://github.com/willvc7/Semi-GraphRAG/actions/workflows/ci.yml)
![Python](https://img.shields.io/badge/Python-3.11+-3776AB?logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-009688?logo=fastapi&logoColor=white)
![DuckDB](https://img.shields.io/badge/DuckDB-FFF000?logo=duckdb&logoColor=black)
![Docker](https://img.shields.io/badge/Docker-2496ED?logo=docker&logoColor=white)

**[▶ 介紹影片（6 分 38 秒）](https://youtu.be/bQi4GIKkF-0)**：設計、評測結果與限制

![實際介面：提問後回答附上已驗證的新聞來源，3D 圖譜同步標示相關實體](docs/images/demo_qa.png)

<sub>左側為附引用的回答，右側 3D 圖譜標示與問題相關的實體。</sub>

## 專案背景

企業導入 LLM 時，最常見的疑慮是「答案能不能信」。一般 RAG 系統即使附上引用，也無法保證引用指向真實存在的來源。

本專案以半導體供應鏈為領域，處理兩個問題：

1. **可驗證性**：回答中的每個引用都必須對應到語料中的新聞，否則拒絕作答。驗證範圍是「來源存在」，不包含「來源支持該句內容」，見[已知限制](#已知限制與未來規劃)。
2. **因果可視化**：以知識圖譜呈現企業、技術與事件之間的影響關係，而不只是一段摘要文字。

## 核心功能

| 功能 | 說明 |
|---|---|
| 引用驗證 | 逐一比對回答中的 `[n]` 與語料中的新聞 URL；驗證失敗時清除快取並重試，仍失敗則拒絕作答 |
| 混合知識圖譜 | 合併靜態產業本體（公司 → 供應鏈上中下游）與 LLM 從新聞抽取的動態因果關係，並對齊實體 ID |
| 受控的實體與關係抽取 | 限定 5 類實體（公司、技術、產品／材料、事件、地點）與 8 類關係（供應、依賴、生產、競爭、投資、位於、導致、緩解）；抽取後以別名表合併同一實體，並以稽核腳本量測合規率 |
| 增量擷取與中斷續傳 | 以 URL 去重；因 API 配額或程式中斷而未完成的文件，下次執行時自動續傳 |
| 3D 圖譜介面 | 互動式力導向圖，可搜尋實體、檢視鄰近關係 |
| 管理介面 | 上傳 CSV、選擇 RSS 來源、監看擷取進度，以及編輯、合併、刪除實體 |
| 可切換的模型供應商 | LLM 與嵌入模型可各自選用雲端 Gemini 或本機 Ollama |

## 評測

2026-12-13 以固定的 30 題實測（[eval/questions.jsonl](eval/questions.jsonl)）：20 題語料中有答案、10 題沒有，題目在看到結果前固定，之後未修改。語料為作者本機的 257 篇新聞，LLM 為 `gemini-flash-lite-latest`，嵌入模型為本機 `bge-m3`。

| 指標 | 結果 |
|---|---|
| 語料沒有答案時，系統拒答 | 10 題中 7 題；另 3 題有回答，但都說明資料查不到 |
| 語料有答案卻被拒答 | 20 題中 0 題 |
| 回答正確性（有答案的 20 題） | 17 題答對、3 題部分答對、0 題答錯 |
| 引用的新聞是否支持該句 | 74 組中 61 組支持、13 組部分支持、0 組不支持 |

回答正確性與引用支持度由 AI 預先標註，再由作者覆核。

**引用驗證未能攔截的案例**：詢問台積電將 GaN 技術授權給哪些公司時，回答把來源中的「1月28日」寫成「2025 年 1 月 28 日」（實際為 2026 年）。由於引用的網址確實存在，該回答通過了驗證。

**解讀限制**

- 題目是看過語料後撰寫的，有答案的題目多半讀一篇新聞就能回答，對系統有利。
- 題數少且只執行一次，重跑結果可能不同。
- 語料未隨 repo 提供，無法直接重現上述數字。

**自行執行**：先停止服務，再指定題組。repo 附有 7 題範例，需先[匯入範例資料](#第一次使用匯入範例資料)；自訂題組的格式同 `eval/questions.jsonl`。

```bash
uv run python -m src.tasks.eval_search --questions eval/sample_questions.jsonl
```

範例題組搭配 5 篇虛構新聞，只用來確認流程可執行，不代表回答品質。

## 系統架構

```mermaid
flowchart TB
    O[產業本體 JSON] --> E[(靜態本體<br/>DuckDB)]
    A[新聞 RSS / CSV] --> B[ETL 去重與過濾<br/>LightRAG 抽取實體與關係]
    B --> D[(動態因果圖<br/>GraphML)]
    E --> G[圖譜合併匯出<br/>3D 圖譜介面]
    D --> G
    D --> R[RAG 生成回答]
    Q[使用者提問] --> R
    R --> H{引用驗證}
    H -->|通過| OK[附來源的回答]
    H -->|失敗| NG[重試，仍失敗則拒答]
```

### 設計重點

- **還原關係方向**：LightRAG 以無向圖儲存關係，實測可判定方向的關係中有 34% 與原文相反。本專案從抽取紀錄重新判定方向，不需額外呼叫 LLM。
- **限定抽取範圍**：以固定的實體與關係類型取代通用提示詞，實體類型合規率由 7.3% 提升至 99.1%，關係類型由 0% 提升至 100%。
- **中斷後可續傳**：文件送進索引後才標記為已處理，配額用盡或程式中斷時不會遺漏資料。

完整的問題、做法與取捨見[設計亮點與取捨](docs/design-highlights.md)。

## 技術棧

| 類別 | 技術 |
|---|---|
| 後端 | Python 3.11+、FastAPI、Pydantic、Uvicorn |
| RAG / 知識圖譜 | LightRAG、GraphML |
| 資料庫 | DuckDB |
| LLM（預設） | Google Gemini `gemini-flash-lite-latest` |
| 嵌入（預設） | 本機 Ollama `bge-m3`（1024 維） |
| 前端 | 原生 JavaScript、3D Force-Graph |
| 工具 | uv、Docker、loguru |

## 快速開始

**需求**

- Python 3.11+ 與 [uv](https://docs.astral.sh/uv/)
- Gemini API key（LLM）
- [Ollama](https://ollama.com/)，並執行 `ollama pull bge-m3`（嵌入）。未啟動 Ollama 時服務仍可啟動，但問答與擷取會失敗

以下指令皆在專案根目錄執行。

```bash
# 1. 安裝相依套件
uv sync

# 2. 設定環境變數：填入 GEMINI_API_KEY 與 ADMIN_API_TOKEN（上傳與管理操作需要）
#    本機開發可改為啟用 APP_ENV=development，未設權杖時管理端點免驗證
cp .env.example .env

# 3. 載入產業本體（需在啟動服務前執行，公司名稱會成為擷取時的 seed 實體）
uv run python -m src.ingestion.ontology_loader

# 4. 啟動服務（預設 http://localhost:8888）
uv run python -m src.api.main
```

也可以使用 Docker。Ollama 仍在主機上執行，`docker-compose.yml` 已設定好連線位址，不需修改 `settings.yaml`：

```bash
docker compose run --rm lightrag-app python -m src.ingestion.ontology_loader
docker compose up --build
```

> 若所在網路會檢查 HTTPS 流量，建置時可能出現 `invalid peer certificate: UnknownIssuer`。請將根憑證放進 `docker/certs/`（見該資料夾的 README）後重新建置。

啟動後可開啟：

- 3D 圖譜介面：<http://localhost:8888/graph-view>
- 管理介面：<http://localhost:8888/graph-view/admin.html>
- API 文件（Swagger）：<http://localhost:8888/api/docs>（開發模式）

### 第一次使用：匯入範例資料

首次啟動時尚未擷取任何新聞，**問答會回傳 503**（引用驗證需要新聞作為比對來源）。可先匯入 repo 附的範例資料：

```bash
# 上傳範例 CSV，回傳 job_id；擷取在背景執行（會呼叫 LLM 抽取實體與關係）
curl -H "X-Admin-Token: <ADMIN_API_TOKEN>" \
  -F "file=@data/samples/sample_news.csv" http://localhost:8888/api/v1/ingest/upload

# 查詢擷取進度：succeeded 即完成；failed 時看 reason（例如 Ollama 未啟動），排除後重新上傳即可續跑
curl http://localhost:8888/api/v1/ingest/jobs/<job_id>

# 提問
curl -X POST http://localhost:8888/api/v1/search \
  -H "Content-Type: application/json" \
  -d '{"query": "台積電的先進製程擴產依賴哪些設備供應商？"}'
```

也可以在管理介面的「資料擷取」分頁上傳。`sample_news.csv` 是為示範撰寫的虛構新聞，連結指向 `example.com`。

### 資料來源

**產業本體**：repo 附小型範例 [`static_ontology.sample.json`](data/ontology/static_ontology.sample.json)（30 家公司、8 個分類）。開發與實測使用約 400 家公司的完整本體，因第三方資料授權限制未收錄。使用自己的資料時，依相同格式存為 `data/ontology/static_ontology.json`，載入時會優先採用。重新載入會讓資料庫與檔案一致，檔案中沒有的公司與分類（例如先前載入的範例）會被移除。

**新聞**：repo 不含真實新聞。可在管理介面上傳 CSV（欄位：`title`、`summary`、`link`、`published_at`），或在「來源與 Seed」分頁勾選 RSS 來源。

**過濾規則**：只收錄至少提到兩個 seed 實體（本體中的公司，加上自訂的 seed）的新聞。與常用詞同形的公司簡稱（如「全新」「大同」）列在 `settings.yaml` 的 `etl.ambiguous_seed_names`，不列入計算；發現誤收時可自行增補。

### 切換模型供應商

`settings.yaml` 的 `llm.provider`（LLM）與 `llm.embedding.provider`（嵌入）各自獨立：

| 供應商 | 設定值 | 需求 |
|---|---|---|
| Gemini | `gemini` | `.env` 中設定 `GEMINI_API_KEY` |
| Ollama | `ollama` | Ollama 服務可連線，且已下載對應模型 |

嵌入預設使用本機模型，避免重建圖譜時受雲端免費額度限制。更換嵌入模型後，必須重建索引（預設保留 LLM 抽取快取，內容未變的段落不會重新呼叫 LLM）：

```bash
uv run python -m src.tasks.reindex_workspace --fresh
```

### 測試與檢查

```bash
uv run pytest
uv run ruff check .

# 僅修改前端 JavaScript 時需要（Node 20.19、22.13 或 24 以上）
npm ci
npm run lint
```

測試涵蓋不需要 LLM 的邏輯，不需要 API key、Ollama 或語料；另以契約測試檢查本專案依賴的 LightRAG 內部行為，避免升級後失效。CI 會執行上述檢查，並建置 Docker 映像檔。

## API

| 方法 | 路徑 | 說明 |
|---|---|---|
| `POST` | `/api/v1/search` | 問答，回傳答案與已驗證的來源 |
| `GET` | `/api/v1/graph/export` | 匯出圖譜的節點與關係 |
| `POST` | `/api/v1/ingest/upload` | 上傳新聞 CSV 並於背景擷取 |

修改資料的端點需要管理權杖。全部端點、請求欄位與錯誤碼見 [API 說明](docs/api.md)。

> **對外部署前**：開發模式只允許本機連線（Docker 除外），其他環境會監聽所有網路介面，且只提供 HTTP。請放在 HTTPS 反向代理（如 Nginx、Caddy）之後，設定 `ADMIN_API_TOKEN` 與 `CORS_ORIGINS`，並保持 `APP_ENV` 未設定（預設為 production）。`/api/v1/search` 沒有內建限流，且每次查詢都可能消耗 LLM 配額，應在反向代理層加上限流。

## 專案結構

```
src/
├── api/          FastAPI 路由與前端靜態檔
├── config/       設定載入（settings.yaml + .env）
├── indexer/      LightRAG 封裝、LLM 供應商工廠、快取管理
├── ingestion/    RSS / CSV 爬蟲、ETL 管線、產業本體載入
├── query/        DuckDB 與文件儲存庫
├── services/     問答（含引用驗證）、圖譜匯出、背景任務
├── tasks/        擷取與維護腳本
└── utils/        日誌、請求追蹤與錯誤分類
tests/            單元測試（不需 LLM／Ollama／語料）
eval/             問答評測題組
data/ontology/    產業本體資料
data/samples/     範例 CSV（虛構新聞）
docs/             技術文件
```

## 已知限制與未來規劃

- **引用驗證**：只確認引用的 URL 存在於語料，尚未檢查該篇新聞是否支持該句內容（實例見[評測](#評測)）
- **抽取品質**：取決於 LLM。實體重複與類型錯誤由正規化處理，品質以 `src.tasks.graph_audit` 量測；關係判斷錯誤仍需在管理介面人工修正。抽取與回答品質不在 CI 中檢查
- **孤立節點**：約四分之一的實體沒有任何關係（以作者本機語料量測），主因是 schema 未涵蓋「採用／屬於」類關係，全圖預設隱藏這些節點。分析見[孤立節點文件](docs/graph-audit/isolated-nodes.md)
- **效能**：`GET /api/v1/entities` 尚未分頁，圖譜匯出每次重讀 GraphML，尚未快取
- **未來規劃**：事件影響傳播分析，例如某供應商斷供時，找出下游受影響的企業

## 技術文件

- [API 說明](docs/api.md)：端點、請求欄位與錯誤碼
- [設計亮點與取捨](docs/design-highlights.md)：各項設計決策的問題、做法與理由，附實測數據
- [孤立節點：成因、取捨與優化方向](docs/graph-audit/isolated-nodes.md)
- [JSONL 資料損毀排查紀錄](docs/jsonl-joined-lines-troubleshooting.md)

## 授權

程式碼與範例資料以 [MIT License](LICENSE) 授權。新聞內容與使用者自備的產業本體不在此範圍。
