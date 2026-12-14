# Semi-GraphRAG

**半導體供應鏈因果知識圖譜 RAG 系統**：從新聞中抽取企業、技術與事件之間的因果關係，建成知識圖譜，並提供**每個答案都附可驗證來源**的問答服務。

[![CI](https://github.com/willvc7/Semi-GraphRAG/actions/workflows/ci.yml/badge.svg)](https://github.com/willvc7/Semi-GraphRAG/actions/workflows/ci.yml)
![Python](https://img.shields.io/badge/Python-3.11+-3776AB?logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-009688?logo=fastapi&logoColor=white)
![DuckDB](https://img.shields.io/badge/DuckDB-FFF000?logo=duckdb&logoColor=black)
![Docker](https://img.shields.io/badge/Docker-2496ED?logo=docker&logoColor=white)

![實際介面：提問後回答附上已驗證的新聞來源，3D 圖譜同步標示相關實體](docs/images/demo_qa.png)

<sub>實際執行畫面：左側為附引用的回答（每個 `[n]` 都已比對到語料中的新聞網址），右側 3D 圖譜標示出與問題相關的實體。</sub>

---

## 專案背景

企業導入 LLM 時，最常見的疑慮是「答案能不能信」。一般 RAG 系統即使附上引用，也無法保證引用指向真實存在的來源。

本專案以半導體供應鏈為領域，聚焦兩個問題：

1. **可驗證性**：系統檢查回答中的每一個引用是否對應到語料中真實存在的新聞；引用對不上時拒絕作答，而不是回傳可能捏造來源的內容。（目前驗證的是「來源存在」，不是「該句由該來源支持」，見[已知限制](#已知限制與未來規劃)。）
2. **因果可視化**：以知識圖譜呈現「哪個事件影響了誰」，讓使用者看到完整的影響鏈，而不只是一段摘要文字。

## 核心功能

| 功能 | 說明 |
|---|---|
| 引用驗證（幻覺攔截） | 回答中的 `[n]` 引用逐一比對語料中的新聞 URL；驗證失敗會清除快取並重試，仍失敗則拒絕回答（服務錯誤回 502、引用驗證失敗回 500） |
| 混合知識圖譜 | 人工維護的產業本體（公司 → 供應鏈上中下游）與 LLM 從新聞抽取的動態因果關係合併，並對齊實體 ID |
| 受控的實體與關係抽取 | 供應鏈 schema：實體 5 類（公司、技術、產品／材料、事件、地點）、關係 8 類（供應、依賴、生產、競爭、投資、位於、導致、緩解）；抽取後以別名表自動合併同一實體（如 TSMC、Samsung → 台積電、三星電子），並以稽核腳本量測合規率 |
| 增量擷取與中斷續傳 | 以 URL 去重；因 API 配額或程式中斷而未完成的文件，下次執行自動續傳 |
| 3D 圖譜介面 | 互動式 3D 力導向圖，可搜尋實體、檢視鄰近關係 |
| 管理介面 | 上傳 CSV、選擇 RSS 來源、監看擷取進度、編輯／合併／刪除實體 |
| LLM 供應商切換 | 雲端 Gemini 與本地 Ollama 可透過設定檔切換 |

## 評測

2026-12-13 以固定的 30 題實測（[eval/questions.jsonl](eval/questions.jsonl)：20 題語料中有答案、10 題沒有；題目在看到結果前固定，之後未修改）。語料為作者本機的 257 篇新聞，模型為 `gemini-flash-lite-latest`，嵌入使用本機 `bge-m3`。

| 指標 | 結果 |
|---|---|
| 語料沒有答案時，系統拒答 | 10 題中 7 題；另 3 題有回答，但都說明資料查不到 |
| 語料有答案卻被拒答 | 20 題中 0 題 |
| 回答正確性（有答案的 20 題） | 17 題答對、3 題部分答對、0 題答錯 |
| 引用的新聞是否支持該句 | 74 組中 61 組支持、13 組部分支持、0 組不支持 |

回答正確性與引用支持度由 AI 預先標註，再由作者覆核。

引用驗證擋不住的錯誤，實測就遇到一例：問台積電把 GaN 技術授權給哪些公司，回答把來源中的「1月28日」寫成「2025 年 1 月 28 日」（實際是 2026 年）。引用的網址確實存在，所以通過了驗證。

解讀這些數字時要注意：

- 題目是看過語料後撰寫的，有答案的題目多半讀一篇新聞就能回答，對系統有利。
- 只執行一次，題數少，重跑結果可能不同。
- 語料未隨 repo 提供，clone 後無法重現上述數字。評測工具可以搭配自己的題組（格式同 `eval/questions.jsonl`）：

```bash
uv run python -m src.tasks.eval_search --questions <你的題組.jsonl>
```

需要 Gemini API key、Ollama 與已擷取的語料，執行前先停掉服務。

想在剛 clone 的專案上試跑，可以先[匯入範例資料](#第一次使用匯入範例資料)，停掉服務後用附的 7 題範例題組：

```bash
uv run python -m src.tasks.eval_search --questions eval/sample_questions.jsonl
```

2026-12-15 在全新副本實測：5 題有答案的全部答出並引用正確的新聞，2 題沒答案的全部拒答。範例資料只有 5 篇虛構新聞，這組題目用來確認流程能跑通，不代表回答品質。

## 系統架構

![系統概念圖：供應關係、因果事件鏈與引用驗證](docs/images/graph_hero.png)

```mermaid
flowchart LR
    subgraph 資料擷取
        A[新聞 RSS / CSV] --> B[ETL<br/>去重・實體共現過濾]
        B --> C[LightRAG<br/>實體與因果關係抽取]
    end

    subgraph 知識儲存
        C --> D[(動態因果圖<br/>GraphML)]
        O[產業本體 JSON] --> E[(DuckDB<br/>靜態本體)]
    end

    subgraph 服務層 FastAPI
        D --> G[圖譜合併匯出]
        E --> G
        G --> V[3D 視覺化介面]

        Q[使用者提問] --> R[RAG 生成回答]
        D --> R
        R --> H{引用驗證}
        H -->|通過| OK[附來源的回答]
        H -->|失敗| NG[重試 / 拒絕作答]
    end
```

## 技術棧

| 類別 | 技術 |
|---|---|
| 後端 | Python 3.11+、FastAPI、Pydantic、Uvicorn |
| RAG / 知識圖譜 | LightRAG、GraphML |
| 資料庫 | DuckDB |
| LLM | Google Gemini `gemini-flash-lite-latest`（可切換 Ollama） |
| 嵌入 | 本機 Ollama `bge-m3`（dim 1024，可切換 Gemini `gemini-embedding-001`） |
| 前端 | 原生 JavaScript、3D Force-Graph |
| 工具 | uv、Docker、loguru |

## 快速開始

**需求**：Python 3.11+、[uv](https://docs.astral.sh/uv/)、Gemini API key（LLM）、本機 [Ollama](https://ollama.com/) 並已 `ollama pull bge-m3`（嵌入；服務本身不需要 Ollama 就能啟動，但未啟動時問答與擷取會失敗，錯誤訊息會指出 Ollama 無法連線）

```bash
# 1. 安裝相依套件
uv sync

# 2. 設定環境變數：複製範本後填入 GEMINI_API_KEY，並設定 ADMIN_API_TOKEN（上傳、擷取等管理操作需要）
#    本機開發也可改為取消註解 APP_ENV=development，未設權杖時管理端點免驗證
cp .env.example .env

# 3. 載入產業本體（需在啟動服務前執行：本體中的公司名稱會成為擷取時的 seed 實體；repo 附的是小型範例，見「資料來源」）
uv run python -m src.ingestion.ontology_loader

# 4. 啟動服務（預設 http://localhost:8888）
uv run python -m src.api.main
```

也可以使用 Docker（依 `uv.lock` 安裝鎖定版本）。Ollama 仍在主機上執行，`docker-compose.yml` 已透過 `LLM_HOST` / `EMBEDDING_HOST` 指向 `host.docker.internal`，不需修改 `settings.yaml`：

```bash
docker compose run --rm lightrag-app python -m src.ingestion.ontology_loader
docker compose up --build
```

> 若網路有 HTTPS 檢查（例如企業的 Zscaler），建置時會出現 `invalid peer certificate: UnknownIssuer`：把該根憑證放進 `docker/certs/`（說明見該資料夾的 README）後重新建置即可。

啟動後可開啟：

- 3D 圖譜介面：<http://localhost:8888/graph-view>
- 管理介面：<http://localhost:8888/graph-view/admin.html>
- API 文件（Swagger）：<http://localhost:8888/api/docs>（開發模式）

> 所有指令需在專案根目錄執行。

### 執行測試

```bash
uv run pytest
uv run ruff check .
```

測試只涵蓋不需要 LLM 的純邏輯（引用驗證、共現過濾、CSV 日期解析、關係方向、擷取工作等），不需要 Gemini API key、Ollama 或 `data/` 下的語料。另有一組 LightRAG 契約測試（`tests/test_lightrag_contract.py`），以假的 LLM 與虛構新聞跑完整擷取流程，檢查本專案依賴的 LightRAG 內部行為在升級後是否仍成立。CI 設定在 `.github/workflows/ci.yml`，於 Python 3.11 與 3.13 執行編譯檢查、ruff（只開錯誤類規則）與測試，並建置 Docker 映像檔、檢查服務與 LLM／嵌入模組能否匯入。

前端沒有建置步驟，執行服務不需要 Node；只有修改 `src/api/static/js/` 時用 ESLint（`eslint:recommended`）檢查，需要 Node 20.19、22.13 或 24 以上，CI 也會執行：

```bash
npm ci
npm run lint
```

### 第一次使用：匯入範例資料

剛啟動時只有靜態產業本體，**尚未擷取任何新聞，此時問答會回傳 503**（引用驗證需要已擷取的新聞作為比對來源）。可先匯入 repo 附的範例資料：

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

上傳需要管理權杖（見[API](#api)）；若 `.env` 設了 `APP_ENV=development` 且未設權杖，可省略 `X-Admin-Token` 標頭。也可以在管理介面的「資料擷取」分頁直接上傳，介面會在需要時詢問權杖。`data/samples/sample_news.csv` 是為示範而撰寫的虛構新聞，連結指向 `example.com`，不代表真實報導。

### 資料來源

**產業本體**：repo 只附一份示範用的小型範例 [`static_ontology.sample.json`](data/ontology/static_ontology.sample.json)（30 家知名公司、8 個本專案自訂分類），不代表完整產業鏈。要用自己的資料，依相同格式放在 `data/ontology/static_ontology.json`（已 gitignore），載入時會優先採用。本專案開發與文中的實測數據使用約 400 家公司的完整本體，因第三方資料授權限制未收錄。

**新聞**：本 repo 不含真實新聞資料。可透過管理介面上傳 CSV（欄位：`title`、`summary`、`link`、`published_at`），或在管理介面的「來源與 Seed」分頁勾選 RSS 來源。擷取時只保留至少提到兩個 seed 實體的文章。

### 切換 LLM 供應商

`settings.yaml` 的 `llm.provider`（LLM）與 `llm.embedding.provider`（嵌入）各自獨立。預設為 Gemini LLM ＋ 本機 Ollama `bge-m3` 嵌入：Gemini free tier 嵌入每日僅 1000 次，整批重建會被拖到數天，改用本機嵌入後不受配額限制。執行前請先啟動 Ollama 並 `ollama pull bge-m3`。

嵌入模型固定記錄在 workspace 的 `embedding_meta.json`；換嵌入模型必須執行 `uv run python -m src.tasks.reindex_workspace --fresh` 重建（預設保留 LLM 抽取快取，已抽取過的段落不再呼叫 LLM）。

### 新聞過濾名單

ETL 只收錄命中至少兩個公司實體的新聞。部分公司簡稱與常用詞同形（如「全新」「大同」），這份排除名單與半導體領域詞都在 `settings.yaml` 的 `etl` 區段，新增本體公司後若發現誤收，加到 `ambiguous_seed_names` 即可，不需改程式。

| 供應商 | 設定值 | 需求 |
|---|---|---|
| Gemini（預設） | `gemini` | `.env` 中設定 `GEMINI_API_KEY` |
| Ollama | `ollama` | Ollama 服務可連線，且已下載對應模型 |

## API

「權杖」欄標 ✅ 的端點會修改資料，需要管理權杖：設定 `ADMIN_API_TOKEN` 後，請求要帶 `X-Admin-Token` 標頭（管理介面會在收到 401 時詢問並暫存於分頁）。未設定權杖時，這些端點只在 `APP_ENV=development` 開放，其他環境一律回 403。其餘唯讀端點不需驗證。

> **對外部署前**：服務本身只提供 HTTP，管理權杖以明文標頭傳送。開放到本機以外時，請放在 HTTPS 反向代理（如 Nginx、Caddy）之後，設定 `ADMIN_API_TOKEN` 與 `CORS_ORIGINS`，並保持 `APP_ENV` 未設定（預設即 production）。另外 `/api/v1/search` 目前沒有限流，每次查詢都會消耗 LLM 配額，公開部署時應在反向代理層加上限流。

| 方法 | 路徑 | 權杖 | 說明 |
|---|---|---|---|
| `POST` | `/api/v1/search` | | 圖譜 RAG 問答，回傳答案與已驗證來源（請求欄位見下表） |
| `GET` | `/api/v1/graph/export` | | 匯出合併後的圖譜節點與關係；`mode=full`（預設）或 `core`，`top_companies` 控制核心視圖的公司數；回應的 `warnings` 標明內容是否不完整（動態圖讀不到、關係方向無法還原） |
| `GET` | `/health` | | 服務狀態：索引、語料、嵌入服務。索引未初始化回 503，其他問題回 200 與 `degraded` |
| `GET` | `/api/v1/entities` | | 列出圖譜實體 |
| `POST` | `/api/v1/entities/edit` | ✅ | 編輯或重新命名實體（只開放名稱、類型、描述；類型須在 schema 內或維持原類型） |
| `POST` | `/api/v1/entities/merge` | ✅ | 合併重複實體 |
| `DELETE` | `/api/v1/entities/{entity_name}` | ✅ | 刪除實體及其關係 |
| `POST` | `/api/v1/ingest/trigger` | ✅ | 於背景觸發新聞擷取與索引，回傳 `job_id` |
| `POST` | `/api/v1/ingest/upload` | ✅ | 上傳 CSV（UTF-8、5 MB 以內）並於背景擷取 |
| `GET` | `/api/v1/ingest/jobs` | | 列出最近的擷取工作（`limit` 1–100，預設 20） |
| `GET` | `/api/v1/ingest/jobs/{job_id}` | | 查詢單一擷取工作狀態（`queued` / `running` / `succeeded` / `failed`） |
| `GET` | `/api/v1/ingest/sources` | | 目前生效的 RSS / CSV 來源 |
| `GET` | `/api/v1/admin/config` | | 目前生效的來源、seed 實體與本體統計 |
| `PUT` | `/api/v1/admin/config` | ✅ | 更新來源與自訂 seed（寫入 `data/admin_overrides.json`，不改 `settings.yaml`） |
| `POST` | `/api/v1/admin/ontology/reload` | ✅ | 重新載入產業本體至 DuckDB（冪等） |

`/api/v1/search` 請求欄位（除 `query` 外皆選填，未指定時用 `settings.yaml`）：

| 欄位 | 值 | 說明 |
|---|---|---|
| `query` | 字串，1–500 字 | 問題 |
| `mode` | `local` / `global` / `hybrid` / `naive` / `mix` | 檢索模式 |
| `top_k` | 1–200 | 檢索的實體／關係數量 |
| `response_length` | `short` / `bullets` / `detailed` | 回答長度：單段簡答、條列重點、多段落。以提示詞控制篇幅，不截斷回答 |
| `temperature` | 0–1 | 生成溫度。快取不區分溫度，同一題重問會直接回傳快取的回答 |
| `only_need_context` | `true` / `false` | 只回傳檢索到的上下文，不生成回答、不做引用驗證（`naive` 以外的模式仍會呼叫 LLM 擷取關鍵字） |

回應範例（`/api/v1/search`）：

```json
{
  "answer": "台積電擴大先進封裝產能，以因應 AI 晶片需求 [1]",
  "used_sources": [
    { "citation_id": 1, "doc_id": "csv_ab12cd34", "url": "https://...", "title": "..." }
  ]
}
```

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

- 自動化測試只涵蓋不需要 LLM 的邏輯；LLM 抽取品質靠 `graph_audit` 與人工檢查，回答品質以[評測](#評測)題組量測，不在 CI 中執行
- 引用驗證只確認引用的 URL 存在於語料，不檢查該句內容是否真的由那篇新聞支持（語意支撐驗證尚未實作，實例見[評測](#評測)）
- 動態圖譜品質取決於 LLM 抽取結果：實體重複與類型錯誤由抽取後的正規化處理（`src.tasks.normalize_graph`），品質以 `src.tasks.graph_audit` 量測；關係判斷錯誤仍需透過管理介面人工修正
- 約四分之一的實體沒有任何關係（孤立節點），主因是 schema 未涵蓋「採用／屬於」類關係（在作者本機語料量測：1844 個中 439 個；該語料未隨 repo 提供）；媒體、股市指數等非實體由 `data/ontology/non_entities.json` 自動移除，其餘在全圖預設隱藏。成因分析、取捨與優化方向見 [docs/graph-audit/isolated-nodes.md](docs/graph-audit/isolated-nodes.md)
- `GET /api/v1/entities` 一次回傳全部實體（約 1800 筆、1 MB），尚未分頁
- `/api/v1/search` 沒有內建限流；圖譜匯出每次重讀 GraphML，尚未快取
- 規劃加入事件影響傳播分析（例如：某供應商斷供時，下游受影響的企業）

## 技術文件

- [設計亮點與取捨](docs/design-highlights.md)：每項設計決策解決什麼問題、怎麼做、為什麼，附實測數據
- [孤立節點：成因、取捨與優化方向](docs/graph-audit/isolated-nodes.md)
- [JSONL 資料損毀排查紀錄](docs/jsonl-joined-lines-troubleshooting.md)

## 授權

程式碼與範例資料以 [MIT License](LICENSE) 授權。新聞內容與使用者自備的產業本體不在此範圍。