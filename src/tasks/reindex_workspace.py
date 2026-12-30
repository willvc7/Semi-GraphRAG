"""整批重建 LightRAG workspace：以 processed_docs.jsonl 為唯一語料來源，
重新抽取/嵌入全部文件（套用 src/indexer/extraction_prompt.py 的供應鏈 schema 提示詞），
結束時自動做別名合併與類型修正，並印出圖譜稽核報告。

使用：
    # 第一次 / 換嵌入模型：先自動備份到 .staging/，再清空 workspace 從零重建
    # （預設保留 LLM 抽取快取，已抽取過的 chunk 不再呼叫 LLM；--drop-cache 可連快取一起清）
    uv run python -m src.tasks.reindex_workspace --fresh
    # 配額用完中斷後（通常隔日）：不清空，只續跑 pending/failed 的文件
    uv run python -m src.tasks.reindex_workspace

注意：
- 不帶 --fresh 時絕不清空 workspace，否則中斷後重跑會把前一天的進度全部刪掉。
- Gemini free tier 有每日配額；整批重建若撞到 429，doc_status 會留下 failed，
  配額重置後不帶 --fresh 再跑一次即可續傳。
- 本指令不改動 data/processed/processed_docs.jsonl；語料為空時直接中止，不會清空 workspace。
- 執行期間請勿同時啟動 API 服務的擷取（兩個程序會同時寫同一個 workspace）。
"""

import argparse
import asyncio
import json
import os
import shutil
import sys
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from src.config.settings import settings
from src.ingestion.jsonl_repair import parse_line_fragments
from src.ingestion.models import SemiconductorDocument

# 與執行中的服務用同一組路徑：--fresh 清空的必須就是接下來要重建的那個 workspace
DEFAULT_JSONL = settings.PROCESSED_DOCS_PATH
DEFAULT_WS = settings.working_dir


def load_corpus(jsonl_path: str):
    docs = []
    with open(jsonl_path, "r", encoding="utf-8") as f:
        for line in f:
            if not line.strip():
                continue
            objs, _repaired = parse_line_fragments(line)
            for o in objs:
                try:
                    docs.append(SemiconductorDocument(**o))
                except Exception as e:
                    print("skip invalid doc:", e)
    seen = set()
    uniq = []
    for d in docs:
        if d.source_url in seen:
            continue
        seen.add(d.source_url)
        uniq.append(d)
    return uniq


LLM_CACHE_FILE = "kv_store_llm_response_cache.json"
# 只保留抽取快取：它只取決於 chunk 內容與抽取提示詞，與嵌入模型無關，重建時可直接命中、省下 LLM 呼叫。
# query/keywords 快取是依舊圖譜產生的答案、summary 依合併結果而定，清空才不會回傳過時內容。
KEEP_CACHE_TYPES = {"extract"}


def _carry_over_extract_cache(backup: str, workspace: str) -> int:
    src = os.path.join(backup, LLM_CACHE_FILE)
    if not os.path.exists(src):
        return 0
    with open(src, "r", encoding="utf-8") as f:
        cache = json.load(f)
    kept = {k: v for k, v in cache.items() if isinstance(v, dict) and v.get("cache_type") in KEEP_CACHE_TYPES}
    if kept:
        with open(os.path.join(workspace, LLM_CACHE_FILE), "w", encoding="utf-8") as f:
            json.dump(kept, f, ensure_ascii=False, indent=2)
    return len(kept)


def backup_and_wipe(workspace: str, keep_extract_cache: bool = True) -> str:
    """把 workspace 完整複製到 .staging/ 後清空，回傳備份路徑。

    預設把 LLM 抽取快取帶回新 workspace（例如換嵌入模型時，已抽取過的 chunk 不必再呼叫 LLM）。
    改了抽取提示詞或 chunk 設定時，提示詞內容不同、快取自然不會命中，無需手動清除。
    """
    backup = os.path.join(".staging", f"lightrag_workspace_backup_{datetime.now():%Y%m%d_%H%M%S}")
    shutil.copytree(workspace, backup)
    # 逐項清空（含 dotfile 與子目錄）；glob("*") 會略過 dotfile，os.remove 遇到目錄會失敗
    for entry in list(os.scandir(workspace)):  # 先列完再刪，不邊列舉邊刪
        if entry.is_dir(follow_symlinks=False):
            shutil.rmtree(entry.path)
        else:
            os.remove(entry.path)
    if keep_extract_cache:
        print("extract cache entries carried over:", _carry_over_extract_cache(backup, workspace))
    return backup


async def main(argv=None):
    sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="以 processed_docs.jsonl 重建 LightRAG workspace")
    parser.add_argument("--fresh", action="store_true", help="先備份到 .staging/ 再清空 workspace，從零重建")
    parser.add_argument("--drop-cache", action="store_true", help="搭配 --fresh：連 LLM 抽取快取也不保留")
    args = parser.parse_args(argv)

    # 先載入語料：語料為空時必須在清空 workspace 之前中止
    if not os.path.exists(DEFAULT_JSONL):
        print(f"找不到語料 {DEFAULT_JSONL}，中止（workspace 未變動）")
        return
    corpus = load_corpus(DEFAULT_JSONL)
    print("corpus docs:", len(corpus))
    if not corpus:
        print("語料為空，中止（workspace 未變動）")
        return

    if args.fresh and os.path.isdir(DEFAULT_WS) and os.listdir(DEFAULT_WS):
        print("workspace backed up to:", backup_and_wipe(DEFAULT_WS, keep_extract_cache=not args.drop_cache))
    elif not args.fresh:
        print("resume mode: workspace kept; only new/pending/failed docs will be processed")

    from src.indexer.engine import GraphIndexer

    idx = GraphIndexer()
    await idx.ensure_initialized()
    # 只送出尚未進 doc_status 的文件。整批重送已存在的內容，LightRAG 會為每篇新增一筆
    # dup-* failed 紀錄（每次 id 都不同），failed 數會無限累積，排程永遠判定「未完成」。
    submitted = await idx.submitted_file_paths()  # 含 dup 紀錄的來源：都是已送過的內容
    print("purged duplicate markers:", await idx.purge_duplicate_markers())
    new_docs = [d for d in corpus if d.source_url not in submitted]
    print(f"new docs to submit: {len(new_docs)} (already in doc_status: {len(corpus) - len(new_docs)})")

    if new_docs:
        # ainsert 會一併處理佇列中既有的 pending/failed/processing 文件
        await idx.rag.ainsert(
            input=[d.content.strip() for d in new_docs],
            file_paths=[d.source_url for d in new_docs],
        )
    else:
        print("resuming stuck docs:", await idx.resume_stuck_docs())

    counts = await idx.rag.doc_status.get_status_counts()
    print("doc_status:", counts)

    # 別名合併與舊類型修正（不剔除節點；需要時另跑 normalize_graph --apply --prune）
    print("normalize:", await idx.normalize_graph())

    from src.tasks.graph_audit import audit, print_report

    print_report(audit(DEFAULT_WS, DEFAULT_JSONL))
    print("PIPELINE DONE")


if __name__ == "__main__":
    asyncio.run(main())