"""processed_docs.jsonl 完整性檢查與修復工具。

常見問題：
- 兩個 JSON 物件被黏在同一行（`}{` 之間缺換行），導致 json.loads 整行失敗。
- 檔案末行缺少換行，導致下一次 append 繼續黏行。
- 行尾混用（CRLF / LF）。

用法：
    python -m src.ingestion.jsonl_repair --check [--path ...]
    python -m src.ingestion.jsonl_repair --repair [--path ...]
"""

import argparse
import json
import os
import sys
import tempfile

DEFAULT_PATH = os.getenv("PROCESSED_DOCS_PATH", "data/processed/processed_docs.jsonl")


def parse_line_fragments(text: str):
    """把一行解析成一個或多個 JSON 物件。

    回傳 (docs, repaired)：
    - docs：成功解析出的物件清單；空清單代表這行完全無法解析。
    - repaired：True 代表這行原本是黏行（含多個 JSON 物件），已被拆開。
    """
    stripped = text.strip()
    if not stripped:
        return [], False
    # 單一物件的快速路徑
    try:
        return [json.loads(stripped)], False
    except json.JSONDecodeError:
        pass

    # 黏行修復：用 raw_decode 依序讀出多個 JSON 值（可正確處理字串內的 }）
    decoder = json.JSONDecoder()
    docs = []
    idx = 0
    n = len(stripped)
    while idx < n:
        while idx < n and stripped[idx] in " \t\r\n":
            idx += 1
        if idx >= n:
            break
        try:
            obj, end = decoder.raw_decode(stripped, idx)
        except json.JSONDecodeError:
            return [], False
        docs.append(obj)
        idx = end
    if not docs:
        return [], False
    return docs, True


def check_jsonl_file(path: str) -> dict:
    """掃描檔案，回傳統計與問題清單（唯讀，不修改檔案）。"""
    if not os.path.exists(path):
        return {
            "exists": False,
            "valid_docs": 0,
            "malformed_lines": 0,
            "joined_lines": [],
            "crlf_lines": 0,
        }
    valid_docs = 0
    malformed_lines = 0
    joined_lines = []
    crlf_lines = 0
    with open(path, "r", encoding="utf-8", newline="") as f:
        for i, line in enumerate(f, 1):
            if line.endswith("\r\n"):
                crlf_lines += 1
            docs, repaired = parse_line_fragments(line)
            if not docs:
                malformed_lines += 1
            else:
                valid_docs += len(docs)
                if repaired:
                    joined_lines.append((i, len(docs)))
    return {
        "exists": True,
        "valid_docs": valid_docs,
        "malformed_lines": malformed_lines,
        "joined_lines": joined_lines,
        "crlf_lines": crlf_lines,
    }


def repair_jsonl_file(path: str) -> dict:
    """檢查並修復 JSONL：拆黏行、統一 LF、原子寫回。

    若檔案健康且已為 LF，則不做任何變更。
    """
    check = check_jsonl_file(path)
    if not check["exists"]:
        return {"status": "skipped", "reason": "file not found", "check": check}

    needs_fix = (
        check["malformed_lines"] > 0
        or bool(check["joined_lines"])
        or check["crlf_lines"] > 0
    )
    if not needs_fix:
        return {"status": "ok", "changed": False, "check": check}

    out_lines = []
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            docs, _repaired = parse_line_fragments(line)
            if not docs:
                continue
            for d in docs:
                out_lines.append(json.dumps(d, ensure_ascii=False))

    content = "\n".join(out_lines) + "\n"

    dir_name = os.path.dirname(os.path.abspath(path)) or "."
    fd, tmp_path = tempfile.mkstemp(dir=dir_name, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            f.write(content)
        os.replace(tmp_path, path)
    except Exception:
        try:
            os.remove(tmp_path)
        except Exception:
            pass
        raise

    after = check_jsonl_file(path)
    return {"status": "repaired", "changed": True, "before": check, "after": after}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="processed_docs.jsonl 完整性檢查與修復")
    parser.add_argument("--path", default=DEFAULT_PATH, help="JSONL 路徑")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--check", action="store_true", help="僅檢查，不修改")
    group.add_argument("--repair", action="store_true", help="檢查並修復")
    args = parser.parse_args(argv)

    if args.check:
        result = check_jsonl_file(args.path)
        print(json.dumps(result, ensure_ascii=False, indent=2, default=str))
        if not result["exists"]:
            return 1
        if result["malformed_lines"] or result["joined_lines"]:
            return 1
        return 0

    try:
        result = repair_jsonl_file(args.path)
    except Exception as e:
        print(f"repair failed: {e}", file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False, indent=2, default=str))
    if result.get("status") == "skipped":
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())