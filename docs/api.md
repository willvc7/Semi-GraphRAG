# API 說明

服務啟動後的預設位址為 `http://localhost:8888`。`APP_ENV=development` 時，也可以在 `/api/docs`（Swagger UI）直接試用。規格檔位於 `/openapi.json`，可匯入 Postman 等工具。其他環境兩者都會關閉。

## 驗證

標示 ✅ 的端點會修改資料或觸發擷取，請求需帶 `X-Admin-Token` 標頭，值為 `.env` 的 `ADMIN_API_TOKEN`。

| 是否設定 `ADMIN_API_TOKEN` | 環境 | 結果 |
|---|---|---|
| 已設定 | 任何環境 | 權杖正確才放行，缺少或錯誤回 401 |
| 未設定 | `APP_ENV=development` | 免驗證 |
| 未設定 | 其他環境（預設） | 一律回 403 |

開發模式直接執行時預設只監聽 `127.0.0.1`，其他裝置無法連入；可用 `API_HOST` 變更。以 Docker 執行時，連接埠會對外開放，請務必設定權杖。

其餘端點不需驗證，包含實體描述、新聞網址與擷取紀錄。

## 端點

### 問答與圖譜

| 方法 | 路徑 | 權杖 | 說明 |
|---|---|---|---|
| `POST` | `/api/v1/search` | | 圖譜 RAG 問答，回傳答案與已驗證來源（詳見[下方說明](#問答post-apiv1search)） |
| `GET` | `/api/v1/graph/export` | | 匯出合併後的圖譜節點與關係；`mode=full`（預設）或 `core`，`top_companies` 控制核心視圖的公司數；回應的 `warnings` 標明內容是否不完整（動態圖讀不到、關係方向無法還原）；節點有其他寫法時附 `aliases` |
| `GET` | `/api/v1/entities` | | 列出圖譜實體；`aliases` 為別名表中的其他寫法 |
| `POST` | `/api/v1/entities/edit` | ✅ | 編輯或重新命名實體（只開放名稱、類型、描述；類型須在 schema 內或維持原類型） |
| `POST` | `/api/v1/entities/merge` | ✅ | 合併重複實體 |
| `DELETE` | `/api/v1/entities/{entity_name}` | ✅ | 刪除實體及其關係 |

### 新聞擷取

| 方法 | 路徑 | 權杖 | 說明 |
|---|---|---|---|
| `POST` | `/api/v1/ingest/trigger` | ✅ | 於背景觸發新聞擷取與索引，回傳 `job_id` |
| `POST` | `/api/v1/ingest/upload` | ✅ | 上傳 CSV（UTF-8、5 MB 以內）並於背景擷取 |
| `GET` | `/api/v1/ingest/jobs` | | 列出最近的擷取工作（`limit` 1–100，預設 20） |
| `GET` | `/api/v1/ingest/jobs/{job_id}` | | 查詢單一擷取工作狀態（`queued` / `running` / `succeeded` / `failed`） |
| `GET` | `/api/v1/ingest/sources` | | 目前生效的 RSS / CSV 來源 |

擷取在背景執行：先取得 `job_id`，再查詢工作狀態。同時只會執行一個擷取工作，其餘排隊等待。

### 管理與狀態

| 方法 | 路徑 | 權杖 | 說明 |
|---|---|---|---|
| `GET` | `/health` | | 服務狀態：索引、語料、嵌入服務。索引未初始化回 503，其他問題回 200 與 `degraded` |
| `GET` | `/api/v1/admin/config` | | 目前生效的來源、seed 實體與本體統計 |
| `PUT` | `/api/v1/admin/config` | ✅ | 更新來源與自訂 seed（寫入 `data/admin_overrides.json`，不改 `settings.yaml`）；`reset_sources` 會還原來源設定，並忽略同一請求的來源清單 |
| `POST` | `/api/v1/admin/ontology/reload` | ✅ | 讓 DuckDB 的產業本體與檔案一致：新增、更新並移除檔案中已不存在的項目。檔案格式有誤時回 500 並保留現有資料 |

## 問答：`POST /api/v1/search`

### 請求欄位

除 `query` 外皆為選填，未指定時使用 `settings.yaml` 的設定。

| 欄位 | 值 | 說明 |
|---|---|---|
| `query` | 字串，1–500 字 | 問題 |
| `mode` | `local` / `global` / `hybrid` / `naive` / `mix` | 檢索模式 |
| `top_k` | 1–200 | 檢索的實體／關係數量 |
| `response_length` | `short` / `bullets` / `detailed` | 回答長度：單段簡答、條列重點、多段落。以提示詞控制篇幅，不截斷回答 |
| `temperature` | 0–1 | 生成溫度。快取不區分溫度，同一題重問會直接回傳快取的回答 |
| `only_need_context` | `true` / `false` | 只回傳檢索到的上下文，不生成回答、不做引用驗證（`naive` 以外的模式仍會呼叫 LLM 擷取關鍵字） |

### 回應範例

```json
{
  "answer": "台積電擴大先進封裝產能，以因應 AI 晶片需求 [1]",
  "used_sources": [
    { "citation_id": 1, "doc_id": "csv_ab12cd34", "url": "https://...", "title": "..." }
  ]
}
```

### 錯誤碼

| 狀態碼 | 情況 | 處理方式 |
|---|---|---|
| 422 | 請求欄位不符規則 | 依回應內容修正欄位 |
| 500 | 重試後仍沒有通過引用驗證的回答，或發生未預期的錯誤 | 調整問題；持續發生時查看日誌 |
| 502 | LLM 或嵌入服務錯誤，例如配額用盡、Ollama 未啟動 | 依 `detail` 指出的原因排除 |
| 503 | 尚未擷取任何新聞，無法驗證引用 | 先匯入新聞 |

`only_need_context` 為 `true` 且找不到相關內容時回 404。
