"""整批重建 LightRAG workspace：以 processed_docs.jsonl 為唯一語料來源，
從零重新抽取/嵌入全部文件（會套用 src/indexer/extraction_prompt.py 的嚴格提示詞）。

用途：
- 提示詞或設定（entity_types / 語言 / chunk 參數）變更後，想讓全圖重新產生時執行。
- 會清空 data/index_output/lightrag_workspace 下所有檔案，故請先備份：
      Copy-Item -Recurse -Force data/index_output/lightrag_workspace <備份目錄>
- 若要保留目前語料清單，本指令不改動 data/processed/processed_docs.jsonl。

注意：Gemini free tier 的嵌入（gemini-embedding-001）有每日 1000 次的配額限制；
一次整批重建（255 份文件）約需數百次嵌入呼叫，若撞到 429 配額錯誤，
doc_status 會留下大量 failed，待配額重置（通常隔日）後再跑一次本指令即可續傳。
"""

import asyncio
import glob
import io
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from src.ingestion.jsonl_repair import parse_line_fragments
from src.ingestion.models import SemiconductorDocument

DEFAULT_JSONL = "data/processed/processed_docs.jsonl"
DEFAULT_WS = "data/index_output/lightrag_workspace"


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


async def main():
    from src.indexer.engine import GraphIndexer

    for p in glob.glob(os.path.join(DEFAULT_WS, "*")):
        os.remove(p)
    print("workspace wiped; files left:", len(glob.glob(os.path.join(DEFAULT_WS, "*"))))

    idx = GraphIndexer()
    await idx.ensure_initialized()

    corpus = load_corpus(DEFAULT_JSONL)
    print("corpus docs:", len(corpus))
    contents = [d.content.strip() for d in corpus]
    urls = [d.source_url for d in corpus]

    await idx.rag.ainsert(input=contents, file_paths=urls)

    from lightrag.base import DocStatus

    counts = await idx.rag.doc_status.get_status_counts()
    print("doc_status:", counts)
    print("PIPELINE DONE")


if __name__ == "__main__":
    asyncio.run(main())