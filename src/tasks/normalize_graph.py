"""手動執行圖譜正規化（別名合併、舊類型修正、移除非實體、剔除 schema 外節點）。

預設只列出計畫（dry-run），不修改任何資料：
    uv run python -m src.tasks.normalize_graph
實際套用合併、類型修正，並刪除 data/ontology/non_entities.json 定義的非實體（媒體、股市指數…）：
    uv run python -m src.tasks.normalize_graph --apply
連同 schema 外節點（person、data、content…）一起刪除：
    uv run python -m src.tasks.normalize_graph --apply --prune

請勿在服務正在擷取時執行（兩個程序會同時寫同一個 workspace）。
擷取流程與 reindex_workspace 在結束時已自動做合併與類型修正（不含 prune）。
"""
import argparse
import asyncio
import sys

from src.indexer.engine import GraphIndexer


async def main(argv=None) -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="LightRAG 圖譜正規化")
    parser.add_argument("--apply", action="store_true", help="實際修改圖譜（預設只列出計畫）")
    parser.add_argument("--prune", action="store_true", help="一併刪除 schema 外節點（需搭配 --apply）")
    args = parser.parse_args(argv)

    result = await GraphIndexer().normalize_graph(prune=args.prune, dry_run=not args.apply)
    if not args.apply:
        plan = result["detail"]
        print("計畫摘要：", result["plan"])
        for target, (sources, etype) in plan.merges.items():
            print(f"  合併 {sources} → {target} ({etype})")
        for name, etype in list(plan.retypes.items())[:30]:
            print(f"  改類型 {name} → {etype}")
        if len(plan.retypes) > 30:
            print(f"  …另有 {len(plan.retypes) - 30} 筆改類型")
        print(f"  非實體節點 {len(plan.removals)} 個（--apply 即刪除，見 data/ontology/non_entities.json）：")
        for name, reason in plan.removals.items():
            print(f"    - {name}（{reason}）")
        print(f"  schema 外節點 {len(plan.prunes)} 個（--prune 才會刪除），例如：{plan.prunes[:15]}")
    else:
        print("結果：", result)


if __name__ == "__main__":
    asyncio.run(main())
