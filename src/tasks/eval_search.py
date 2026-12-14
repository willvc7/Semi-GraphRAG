"""問答評測：量測拒答率、誤拒率與引用支持率。

    uv run python -m src.tasks.eval_search                        # 跑完整題組（會呼叫 LLM）
    uv run python -m src.tasks.eval_search --run-dir <目錄>        # 續跑：只補沒跑過與服務錯誤的題目
    uv run python -m src.tasks.eval_search --report <目錄> [--labels labels.json]   # 只重算數字

題目在 eval/questions.jsonl；結果寫到 .staging/eval/<時間>/（含新聞內文，不進版控）。
走與 API 相同的 SearchService，每題先清掉該題的查詢快取。執行時不要同時啟動服務（共用 workspace 檔案）。

拒答率與誤拒率由程式直接算出；「引用的新聞是否支持該句」與「回答是否正確」要人工判讀：
用瀏覽器開啟結果目錄的 labeling.html 標註、匯出 labels.json，再以 --report 併入。
"""
import argparse
import asyncio
import json
import os
import re
from datetime import datetime
from pathlib import Path

from src.utils.logger import logger  # 第一個專案 import：載入 .env
from fastapi import HTTPException
from src.utils.errors import REFUSAL_DETAIL

QUESTIONS = Path("eval/questions.jsonl")
OUTPUT_ROOT = Path(".staging/eval")

_SENTENCE = re.compile(r"[^。！？\n]+[。！？]?(?:\s*\[\d+\])*[。！？]?")
_CITATION = re.compile(r"\[(\d+)\]")


def classify_error(status_code: int, detail: str) -> str:
    """引用驗證失敗（500 + REFUSAL_DETAIL）才算拒答；502/503 與連續例外是服務問題。"""
    return "refused" if status_code == 500 and REFUSAL_DETAIL in str(detail) else "service_error"


def citation_pairs(answer: str, sources: list[dict]) -> list[dict]:
    """把回答拆成（句子, 引用來源）配對，一句有幾個引用就有幾筆。"""
    by_id = {s["citation_id"]: s for s in sources}
    pairs = []
    for line in answer.split("\n"):
        for sentence in _SENTENCE.findall(line):
            for n in dict.fromkeys(int(m) for m in _CITATION.findall(sentence)):
                if n in by_id:
                    pairs.append({"sentence": sentence.strip(), "citation_id": n,
                                  "url": by_id[n]["url"], "title": by_id[n]["title"]})
    return pairs


def summarize(questions: list[dict], results: dict[str, dict], labels: dict | None = None) -> dict:
    """只回傳筆數（分子／分母），題數少，不換算百分比。"""
    labels = labels or {}
    done = [(q, results[q["id"]]) for q in questions
            if q["id"] in results and results[q["id"]]["status"] != "service_error"]
    unanswerable = [r for q, r in done if not q["answerable"]]
    answerable = [(q, r) for q, r in done if q["answerable"]]
    answered = [(q, r) for q, r in answerable if r["status"] == "answered"]
    with_sources = [(q, r) for q, r in answered if q["sources"]]

    def count(values: dict) -> dict:
        out: dict[str, int] = {}
        for value in values.values():
            out[value] = out.get(value, 0) + 1
        return out

    return {
        "questions": len(questions),
        "completed": len(done),
        "service_errors": sum(1 for r in results.values() if r["status"] == "service_error"),
        "unanswerable_refused": [sum(1 for r in unanswerable if r["status"] == "refused"), len(unanswerable)],
        "answerable_refused": [sum(1 for _, r in answerable if r["status"] == "refused"), len(answerable)],
        # 引用到出題時依據的新聞；其他新聞也可能支持答案，所以這是下限
        "cited_expected_source": [
            sum(1 for q, r in with_sources if {s["url"] for s in r["sources"]} & set(q["sources"])),
            len(with_sources),
        ],
        "citation_pairs": sum(len(citation_pairs(r["answer"], r["sources"]))
                              for _, r in done if r["status"] == "answered"),
        "human_citation_labels": count(labels.get("citation", {})),
        "human_answer_labels": count(labels.get("answer", {})),
    }


_PAGE = """<!doctype html>
<html lang="zh-Hant"><meta charset="utf-8"><title>評測標註</title>
<style>
 body{font-family:"Microsoft JhengHei",sans-serif;max-width:860px;margin:24px auto;padding:0 16px;line-height:1.7}
 section{border:1px solid #ccc;border-radius:8px;padding:12px 16px;margin:16px 0}
 .sentence{background:#fff7d6;padding:8px;border-radius:4px}
 .article{white-space:pre-wrap;background:#f4f4f4;padding:8px;max-height:320px;overflow:auto}
 label{margin-right:16px} header{position:sticky;top:0;background:#fff;padding:8px 0;border-bottom:1px solid #ccc}
</style>
<header><button id="export">匯出 labels.json</button> <span id="progress"></span></header>
<main></main>
<script>
const DATA = __DATA__;
const KEY = "eval-labels-" + DATA.run;
const labels = JSON.parse(localStorage.getItem(KEY) || '{"citation":{},"answer":{}}');
const main = document.querySelector("main");
let total = 0;
const el = (tag, text, cls) => {
  const node = document.createElement(tag);
  if (text) node.textContent = text;
  if (cls) node.className = cls;
  return node;
};
function progress() {
  const done = Object.keys(labels.citation).length + Object.keys(labels.answer).length;
  document.getElementById("progress").textContent = `已標 ${done} / ${total}`;
}
function choices(group, id, options) {
  total += 1;
  const box = el("p");
  for (const option of options) {
    const label = el("label");
    const radio = el("input");
    radio.type = "radio";
    radio.name = group + id;
    radio.checked = labels[group][id] === option;
    radio.onchange = () => { labels[group][id] = option; localStorage.setItem(KEY, JSON.stringify(labels)); progress(); };
    label.append(radio, " " + option);
    box.append(label);
  }
  return box;
}
for (const item of DATA.items) {
  const section = el("section");
  section.append(el("h3", `${item.id}　${item.question}`), el("p", "預期：" + item.expected), el("div", item.answer, "article"));
  section.append(el("p", "整題回答："), choices("answer", item.id,
    item.answerable ? ["答對", "部分答對", "答錯"] : ["有說明查不到", "編造或答非所問"]));
  item.pairs.forEach((pair, i) => {
    const link = el("a", `[${pair.citation_id}] ${pair.title}`);
    if (pair.url) link.href = pair.url;
    link.target = "_blank";
    const details = el("details");
    details.append(el("summary", "看新聞內文"), el("div", pair.article, "article"));
    section.append(el("hr"), el("div", pair.sentence, "sentence"), link, details,
      el("p", "這篇新聞支持這句話嗎？"), choices("citation", `${item.id}-${i}`, ["支持", "部分支持", "不支持"]));
  });
  main.append(section);
}
progress();
document.getElementById("export").onclick = () => {
  const link = el("a");
  link.href = URL.createObjectURL(new Blob([JSON.stringify(labels, null, 2)], {type: "application/json"}));
  link.download = "labels.json";
  link.click();
};
</script></html>
"""


def _web_url(url: str) -> str:
    """語料網址來自 CSV／RSS，只讓 http(s) 成為可點的連結（javascript: 之類一律拿掉）。"""
    return url if url.lower().startswith(("http://", "https://")) else ""


def labeling_page(run: str, questions: list[dict], results: dict[str, dict], articles: dict[str, str]) -> str:
    items = []
    for q in questions:
        r = results.get(q["id"])
        if not r or r["status"] != "answered":
            continue
        pairs = [{**p, "url": _web_url(p["url"]), "article": articles.get(p["url"], "（語料中找不到內文）")}
                 for p in citation_pairs(r["answer"], r["sources"])]
        items.append({"id": q["id"], "question": q["question"], "expected": q["expected"],
                      "answerable": q["answerable"], "answer": r["answer"], "pairs": pairs})
    # 內文可能含 </script>，跳脫後才能安全嵌進頁面
    data = json.dumps({"run": run, "items": items}, ensure_ascii=False).replace("<", "\\u003c")
    return _PAGE.replace("__DATA__", data)


def _read_jsonl(path: Path) -> list[dict]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def _load_results(run_dir: Path) -> dict[str, dict]:
    return {r["id"]: r for r in _read_jsonl(run_dir / "results.jsonl")}  # 同一題重跑時以最後一筆為準


def _load_articles() -> dict[str, str]:
    from src.query.doc_repository import get_document_repository

    path = Path(get_document_repository().file_path)
    return {d["source_url"]: d["content"] for d in _read_jsonl(path)}


async def run(run_dir: Path, questions: list[dict], delay: float) -> None:
    from src.api.models import SearchRequest
    from src.config.settings import settings
    from src.query.doc_repository import get_document_repository
    from src.services.search_service import SearchService, get_indexer

    indexer = get_indexer()
    service = SearchService(get_document_repository(), indexer)
    await indexer.ensure_initialized()

    meta = {
        "started_at": datetime.now().isoformat(timespec="seconds"),
        "llm": f"{settings.llm.provider}/{settings.llm.model}",
        "embedding": f"{settings.llm.embedding.provider}/{settings.llm.embedding.model}",
        "mode": settings.llm.rag.mode,
        "max_retries": settings.llm.rag.max_retries,
        "corpus_documents": await service.doc_repo.document_count(),
    }
    (run_dir / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")

    attempts = 0
    original_query = indexer.query

    async def counted_query(*args, **kwargs):
        nonlocal attempts
        attempts += 1
        return await original_query(*args, **kwargs)

    indexer.query = counted_query
    warnings: list[str] = []
    sink = logger.add(lambda m: warnings.append(m.record["message"]), level="WARNING",
                      filter=lambda r: r["message"].startswith("Attempt"))
    previous = _load_results(run_dir)
    pending = [q for q in questions
               if q["id"] not in previous or previous[q["id"]]["status"] == "service_error"]
    try:
        for n, q in enumerate(pending, 1):
            attempts = 0
            warnings.clear()
            await indexer.invalidate_query_cache(q["question"])
            record = {"id": q["id"], "status": "answered", "answer": "", "sources": [], "detail": ""}
            try:
                request = SearchRequest(query=q["question"])
                response = await service.execute_search(request.query, **request.model_dump(exclude_none=True))
                record["answer"] = response.answer
                record["sources"] = [s.model_dump() for s in response.used_sources]
            except HTTPException as e:
                record["status"] = classify_error(e.status_code, e.detail)
                record["detail"] = f"{e.status_code} {e.detail}"
            record["attempts"] = attempts
            record["warnings"] = list(warnings)
            with open(run_dir / "results.jsonl", "a", encoding="utf-8") as f:
                f.write(json.dumps(record, ensure_ascii=False) + "\n")
            print(f"[{n}/{len(pending)}] {q['id']} {record['status']} (嘗試 {attempts} 次)", flush=True)
            if n < len(pending):
                await asyncio.sleep(delay)
    finally:
        logger.remove(sink)
        indexer.query = original_query
        await indexer.close()


def report(run_dir: Path, questions: list[dict], labels_path: str | None) -> dict:
    results = _load_results(run_dir)
    labels = json.loads(Path(labels_path).read_text(encoding="utf-8")) if labels_path else None
    summary = summarize(questions, results, labels)
    (run_dir / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    if not labels_path:  # 併入標註時不重寫標註頁
        page = labeling_page(run_dir.name, questions, results, _load_articles())
        (run_dir / "labeling.html").write_text(page, encoding="utf-8")
    return summary


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--questions", default=str(QUESTIONS))
    parser.add_argument("--run-dir", help="續跑既有的結果目錄")
    parser.add_argument("--report", metavar="RUN_DIR", help="不呼叫 LLM，只重算數字")
    parser.add_argument("--labels", help="配合 --report：人工標註匯出的 labels.json")
    parser.add_argument("--ids", help="只跑指定題號，逗號分隔")
    parser.add_argument("--delay", type=float, default=8.0, help="題與題之間停幾秒（避免超過 LLM 速率限制）")
    args = parser.parse_args()

    questions = _read_jsonl(Path(args.questions))
    if not questions:
        raise SystemExit(f"讀不到題目：{os.path.abspath(args.questions)}")

    if args.report:
        run_dir = Path(args.report)
        # 只查目錄不夠：指到別的既有目錄會默默寫出全是 0 的結果
        if not (run_dir / "results.jsonl").is_file():
            raise SystemExit(f"不是評測結果目錄（找不到 results.jsonl）：{run_dir.resolve()}")
        if args.labels and not Path(args.labels).is_file():
            raise SystemExit(f"找不到標註檔：{Path(args.labels).resolve()}")
    else:
        run_dir = Path(args.run_dir) if args.run_dir else OUTPUT_ROOT / datetime.now().strftime("%Y%m%d-%H%M%S")
        run_dir.mkdir(parents=True, exist_ok=True)
        selected = set(args.ids.split(",")) if args.ids else None
        asyncio.run(run(run_dir, [q for q in questions if not selected or q["id"] in selected], args.delay))

    print(json.dumps(report(run_dir, questions, args.labels), ensure_ascii=False, indent=2))
    print(f"結果目錄：{run_dir}")


if __name__ == "__main__":
    main()