"""圖譜品質稽核：量測目前 LightRAG workspace 是否符合 schema。

只讀檔案（graphml、doc_status、processed_docs.jsonl），不初始化 LightRAG、不呼叫 LLM，
可隨時執行。用來在重建前後各跑一次，量化 schema 與正規化的效果。

使用：
    uv run python -m src.tasks.graph_audit
    uv run python -m src.tasks.graph_audit --json docs/graph-audit/before.json --label before
"""
import argparse
import json
import os
import re
import sys
from collections import Counter
from datetime import datetime

import networkx as nx

from src.indexer.normalizer import load_alias_table, load_non_entity_rules, plan_normalization
from src.indexer.schema import ENTITY_TYPES, LEGACY_TYPE_MAP, relation_types_of
from src.ingestion.jsonl_repair import parse_line_fragments

DEFAULT_WS = "data/index_output/lightrag_workspace"
DEFAULT_JSONL = "data/processed/processed_docs.jsonl"

# 事件節點若只是日期/季度（「第四季」「12月18日」「2026年第一季」），代表抽取把時間誤當事件
DATE_LIKE = re.compile(r"^(event_)?(\d{4}年)?(第[一二三四1-4]季|q[1-4]|\d{1,2}月(\d{1,2}日)?|\d{4}年)$", re.I)


def _pct(part: int, total: int) -> float:
    return round(100.0 * part / total, 1) if total else 0.0


def audit(workspace: str = DEFAULT_WS, jsonl_path: str = DEFAULT_JSONL) -> dict:
    graphml = os.path.join(workspace, "graph_chunk_entity_relation.graphml")
    G = nx.read_graphml(graphml) if os.path.exists(graphml) else nx.Graph()

    nodes = {n: d for n, d in G.nodes(data=True)}
    types = Counter((d.get("entity_type") or "").lower() for d in nodes.values())
    in_schema = sum(c for t, c in types.items() if t in ENTITY_TYPES)
    mappable = sum(c for t, c in types.items() if t not in ENTITY_TYPES and t in LEGACY_TYPE_MAP)

    rel_types = Counter()
    rel_ok = 0
    multi_type_edges = 0
    for _, _, d in G.edges(data=True):
        types_found = relation_types_of(d.get("keywords") or "")
        if types_found:
            rel_ok += 1
        if len(types_found) > 1:
            multi_type_edges += 1
        for rt in types_found or ["(none)"]:
            rel_types[rt] += 1
    n_edges = G.number_of_edges()

    date_like_events = [
        n for n, d in nodes.items()
        if (d.get("entity_type") or "").lower() == "event" and DATE_LIKE.match(re.sub(r"\s+", "", n))
    ]

    degrees = dict(G.degree())
    plan = plan_normalization(nodes, degrees, load_alias_table(), load_non_entity_rules())
    dup_groups = {t: s for t, (s, _) in plan.merges.items()}
    # 孤立比例依類型拆開：technology 偏高代表 schema 缺「採用／屬於」這類關係
    isolated_by_type = Counter(
        (nodes[n].get("entity_type") or "").lower() for n, d in degrees.items() if d == 0
    )

    # 語料覆蓋率：processed_docs.jsonl 的不重複 URL 有多少已在 LightRAG doc_status
    corpus_urls = set()
    if os.path.exists(jsonl_path):
        with open(jsonl_path, "r", encoding="utf-8") as f:
            for line in f:
                if line.strip():
                    for doc in parse_line_fragments(line)[0]:
                        if doc.get("source_url"):
                            corpus_urls.add(doc["source_url"].strip())
    status_path = os.path.join(workspace, "kv_store_doc_status.json")
    doc_status = {}
    if os.path.exists(status_path):
        with open(status_path, "r", encoding="utf-8") as f:
            doc_status = json.load(f)
    # dup-* 是 LightRAG 的「重複送件」紀錄（status=failed、無內容），不是待處理文件，不計入
    dup_markers = sum(1 for k in doc_status if k.startswith("dup-"))
    doc_status = {k: v for k, v in doc_status.items() if not k.startswith("dup-")}
    status_counts = Counter(v.get("status") for v in doc_status.values())
    indexed_urls = {v.get("file_path") for v in doc_status.values() if v.get("status") == "processed"}

    return {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "nodes": len(nodes),
        "edges": n_edges,
        "isolated_nodes": sum(1 for d in degrees.values() if d == 0),
        "isolated_by_type": dict(isolated_by_type.most_common()),
        "non_entity_nodes": len(plan.removals),
        "non_entity_examples": list(plan.removals)[:15],
        "entity_types": dict(types.most_common()),
        "entity_type_compliance_pct": _pct(in_schema, len(nodes)),
        "legacy_mappable_nodes": mappable,
        "out_of_schema_nodes": len(nodes) - in_schema - mappable,
        "date_like_event_nodes": len(date_like_events),
        "relation_types": dict(rel_types.most_common()),
        "relation_type_compliance_pct": _pct(rel_ok, n_edges),
        "multi_relation_type_edges": multi_type_edges,
        "duplicate_entity_groups": len(dup_groups),
        "duplicate_entity_examples": dict(list(dup_groups.items())[:10]),
        "corpus_unique_urls": len(corpus_urls),
        "indexed_docs": len(indexed_urls),
        "corpus_coverage_pct": _pct(len(corpus_urls & indexed_urls), len(corpus_urls)),
        "doc_status": dict(status_counts),
        "duplicate_submission_markers": dup_markers,
    }


def print_report(r: dict) -> None:
    print(f"== 圖譜稽核 {r['generated_at']}")
    print(f"節點 {r['nodes']}，邊 {r['edges']}，孤立節點 {r['isolated_nodes']}（依類型 {r.get('isolated_by_type', {})}）")
    print(f"  非實體節點（媒體／股市指數…，正規化會自動刪除）：{r.get('non_entity_nodes', 0)} {r.get('non_entity_examples', [])}")
    print(f"實體類型合規率 {r['entity_type_compliance_pct']}%（可對應舊類型 {r['legacy_mappable_nodes']}，schema 外 {r['out_of_schema_nodes']}）")
    print(f"  類型分布：{r['entity_types']}")
    print(f"  日期誤當事件的節點：{r['date_like_event_nodes']}")
    print(f"關係類型合規率 {r['relation_type_compliance_pct']}%（同一條邊含多種關係類型 {r['multi_relation_type_edges']} 條）")
    print(f"  關係分布：{r['relation_types']}")
    print(f"重複實體群組 {r['duplicate_entity_groups']}：{r['duplicate_entity_examples']}")
    print(f"語料覆蓋率 {r['corpus_coverage_pct']}%（已索引 {r['indexed_docs']} / 語料 {r['corpus_unique_urls']}），doc_status {r['doc_status']}")


def main(argv=None) -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="稽核 LightRAG 圖譜是否符合 schema")
    parser.add_argument("--workspace", default=DEFAULT_WS)
    parser.add_argument("--jsonl", default=DEFAULT_JSONL)
    parser.add_argument("--json", help="另存完整結果為 JSON（供前後比較）")
    parser.add_argument("--label", default="", help="寫入 JSON 的標籤，例如 before / after")
    args = parser.parse_args(argv)

    report = audit(args.workspace, args.jsonl)
    if args.label:
        report["label"] = args.label
    print_report(report)
    if args.json:
        os.makedirs(os.path.dirname(args.json) or ".", exist_ok=True)
        with open(args.json, "w", encoding="utf-8") as f:
            json.dump(report, f, ensure_ascii=False, indent=2)
        print(f"已寫入 {args.json}")


if __name__ == "__main__":
    main()
