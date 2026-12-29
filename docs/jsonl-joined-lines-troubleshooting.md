# processed_docs.jsonl 黏行（Joined Lines）問題排除指南

## 問題症狀

- `/api/v1/search` 回傳 500，錯誤訊息：
  `讀取來源文件尋找 URL 失敗: Extra data: line 1 column N`
- 或 log 出現：`loaded cache size: 0`
- 即使 RAG 回應格式完全正確（含 `[1]` `[2]` 引用），引用驗證也永遠失敗 → 快取失效 → 500

## 根因

`data/processed/processed_docs.jsonl` 是 append-only 的 JSONL 檔案，每行必須恰好是一個 JSON 物件。

當**兩個 JSON 物件被黏在同一行**（`}{` 之間缺換行），例如：

```
...}{"doc_id":"rss_xxx"
```

`json.loads(line)` 會拋 `Extra data`。舊版 `DocumentRepository` 是 **all-or-nothing** 讀取：任一行解析失敗就放棄整份檔案 → 記憶體快取全空 → 所有搜尋的 `[n]` 引用都找不到 URL → 全部判定為幻覺 → 500。

### 黏行如何產生

1. **併發 ingest**：`job_service.submit` 每個 trigger 都 `asyncio.create_task`，無鎖。實證：`jobs.jsonl` 曾出現兩筆 job 相隔 44 秒同時在跑。
2. **末行無換行**：若檔案最後一筆資料沒以 `\n` 結尾（例如手動編輯、異常中斷），下次 `append` 會直接黏在上一個物件後面。
3. 檔案本身不會自我修復（append-only、壞行永遠保留）。

## 快速診斷

```bash
# 從 repo root 執行
uv run python -m src.ingestion.jsonl_repair --check
```

預期輸出（健康；`valid_docs` 依語料而定，此為 2026-08-14 修復後的數字，2026-12-10 為 257）：

```json
{
  "exists": true,
  "valid_docs": 267,
  "malformed_lines": 0,
  "joined_lines": [],
  "crlf_lines": 0
}
```

- `malformed_lines > 0` 或 `joined_lines` 非空 → 檔案有問題。
- 搜尋 500 但 `--check` 顯示健康 → 請檢查「LLM 回傳格式」（海力士案例：輸出標題非 URL）與「引用格式」（台積電案例：內文是 `[註：N]`，regex 抓不到）。

## 修復

```bash
uv run python -m src.ingestion.jsonl_repair --repair
```

`--repair` 會：拆 `}{` 黏行、統一 LF 行尾、暫存檔 + `os.replace` 原子寫回。**同一個修復函式已內建於 `ETLPipeline._save_to_jsonl`**，每次 commit 後自動檢查並修復，手動修復只在檔案已被外部改壞時才需要。

## 現有防護（2026-08-14 起生效）

| 層級 | 位置 | 作用 |
|------|------|------|
| 併發序列化 | `src/tasks/ingest.py` `_pipeline_lock` | 同時間只跑一個 pipeline，後到的 trigger 排隊等待（`waiting_for_previous`） |
| 加鎖 append | `src/ingestion/pipeline.py` `_jsonl_write_lock` | 序列化對 JSONL / seen_urls 的寫入 |
| 末行補換行 | `pipeline.py` `_ensure_trailing_newline` | append 前若檔末不是 `\n` 先補上，杜絕黏行 |
| 寫後自動修復 | `pipeline.py` `_save_to_jsonl` | commit 後呼叫 `repair_jsonl_file`，發現黏行/CRLF 立即修復 |
| 同批次去重 | `pipeline.py` `process` / `commit` | 同一批次中重複的 URL（多個 RSS 來源轉載同一篇）只送出、寫入一次（2026-12 起） |
| 讀取端耐受 | `src/query/doc_repository.py` | 壞行自動拆解/跳過，不再 all-or-nothing；mtime 變更即重載 |
| CLI 工具 | `src/ingestion/jsonl_repair.py` | `--check` / `--repair` 人工診斷與修復 |

## 事件紀錄（2026-08-14 調查）

- 2026-08-08 前：黏行已存在（由 7/31–8/1 的 docs 造成），`_load_jsonl_urls` 靜默跳過壞行，故 ETL 正常、搜尋卻失敗。
- 2026-08-14 15:36:42 ingest 只 append、壞行原樣保留；15:39–15:40 美光／海力士／台積電三次搜尋失敗（前兩者起因於快取是空的，台積電是 `[註：N]` 格式問題）。
- 2026-08-14 17:25 手動修復 line 232（兩個物件：`csv_92c787f6` + `rss_9fb3c4fc` 黏行）→ 267 筆合法文件。
- 2026-08-14 17:45 上述防護全部上線並通過驗證（`--check` 健康、黏行修復保真、併發鎖序列化）。

## 相關檔案

- `data/processed/processed_docs.jsonl` — 文件資料庫（搜尋引用驗證的唯一資料來源）
- `data/processed/seen_urls.txt` — 已提交 URL 歷史
- `data/processed/jobs.jsonl` — job 記錄（併發證據）
