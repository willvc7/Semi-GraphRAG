import re
import inspect
from fastapi import HTTPException, Depends
from src.utils.logger import logger
from src.config.settings import settings
from src.query.doc_repository import DocumentRepository, get_document_repository
from src.indexer.engine import GraphIndexer, QueryFailedError
from src.api.models import SearchResponse, SourceItem
# 舊版一律說「LLM 過載或配額用盡」，Ollama 嵌入服務沒開也是同一句，會讓人查錯方向；
# 分類邏輯與背景擷取共用，放在 src/utils/errors.py
from src.utils.errors import describe_service_failure


# =====================================================================
# Singleton Instance & Dependency Injection for Indexer
# =====================================================================
indexer_instance = GraphIndexer()


# References 條目裡的 URL。LightRAG 給模型的參考清單只有 URL（file_path），但模型偶爾會加句號、
# 包成 Markdown 連結 [標題](URL) 或在 URL 後補標題；先抽出 URL 再比對，比對本身仍要求與語料完全相等。
_URL_IN_TEXT = re.compile(r"https?://[^\s<>\[\]「」『』（）【】《》\"'`]+")
_URL_TRAILING_PUNCT = "。．.,，、;；:：!！?？*_"

# 引用範圍 [1-3] / [1–3] / [1~3]，可與合併式混用 [1, 3-5]
_CITATION_ITEM = r"\d+(?:\s*[-–—~]\s*\d+)?"
_CITATION_LIST_PATTERN = re.compile(rf"\[\s*({_CITATION_ITEM}(?:\s*[,，、]\s*{_CITATION_ITEM})*)\s*\]")
_MAX_CITATION_RANGE = 20  # [2020-2026] 這類展開後也會因找不到條目而被拒；上限只是防止 [1-99999] 炸開


def extract_reference_target(text: str) -> str:
    """References 條目的比對鍵：有 URL 就取 URL（去掉尾端標點與不成對的右括號），否則原樣回傳。"""
    s = text.strip().strip("*_` ").strip()
    m = _URL_IN_TEXT.search(s)
    if not m:
        return s
    url = m.group(0)
    while url:
        if url[-1] in _URL_TRAILING_PUNCT:
            url = url[:-1]
        elif url[-1] == ")" and url.count("(") < url.count(")"):
            url = url[:-1]
        else:
            break
    return url


def expand_citation_groups(text: str) -> str:
    """把 [1, 2]、[1-3]、[1, 3-5] 展開成 [1][2]…，之後統一以單一 [n] 驗證與重新編號。

    範圍不展開的話會被當成非數字標記整份拒答；直接放行則等於讓未驗證的引用過關。
    倒序或過大的範圍維持原樣，交給後續驗證拒絕。
    """
    def expand(match: re.Match) -> str:
        ids: list[int] = []
        for item in re.split(r"\s*[,，、]\s*", match.group(1).strip()):
            bounds = [int(x) for x in re.findall(r"\d+", item)]
            if len(bounds) == 1:
                ids.append(bounds[0])
                continue
            lo, hi = bounds
            if lo > hi or hi - lo + 1 > _MAX_CITATION_RANGE:
                return match.group(0)
            ids.extend(range(lo, hi + 1))
        return "".join(f"[{n}]" for n in ids)

    return _CITATION_LIST_PATTERN.sub(expand, text)

def get_indexer() -> GraphIndexer:
    return indexer_instance


class SearchService:
    def __init__(
        self, 
        doc_repo: DocumentRepository, 
        indexer: GraphIndexer
    ):
        self.doc_repo = doc_repo
        self.indexer = indexer

        self.ref_block_pattern = re.compile( 
            r'###\s*(?:references|參考.{0,2}|参考.{0,2})\s*(?:\n|:|-)?\s*([\s\S]+)',
            re.IGNORECASE
        )
        self.line_pattern = re.compile(
            r'^\s*[-*+]?\s*\*?\[?(\d+)\]?\.?\s*(.+)$'
        )
        # 非數字的方括號引用（如 [美光]、[DDR5]、[KG]）：無法對應任何來源，視為未驗證。
        # 排除 Markdown 連結 [文字](網址)。
        self.non_numeric_tag_pattern = re.compile(r'\[(?!\d+\])([^\[\]\n]{1,60})\](?!\()')

    async def execute_search(self, query_text: str, **kwargs) -> SearchResponse:
        """
        執行圖譜搜索，並將動態參數透傳給 RAG 引擎
        """
        logger.info(f"Received search request: {query_text}")

        # 引用驗證以 processed_docs.jsonl 為唯一真實來源；語料為空時任何回答都不可能通過驗證
        if await self.doc_repo.document_count() == 0:
            raise HTTPException(
                status_code=503,
                detail="尚未擷取任何新聞文件，無法驗證引用來源。請先上傳 CSV 或執行擷取後再查詢。",
            )

        query_kwargs = {k: v for k, v in kwargs.items() if k != "query"}

        if query_kwargs.get("only_need_context"):
            return await self._retrieve_context_only(query_text, query_kwargs)

        max_retries = max(1, settings.llm.rag.max_retries)
        attempt = 0
        full_answer = ""
        real_sources_map = {}
        # 任一輪遇到服務錯誤（嵌入/LLM 連線、配額、過載、空回應）就記下來，不隨下一輪重設：
        # 舊版只看最後一輪，「第 1 輪 429 → 第 2 輪回答缺引用」會回 500 叫使用者調整問題，方向完全錯誤。
        service_failed = False
        citation_failed = False  # 任一輪拿到回答但未通過引用驗證
        failure_message = ""  # LightRAG 回報的原始錯誤，用來判斷是嵌入還是 LLM 出問題

        while attempt < max_retries:
            attempt += 1
            logger.info(f"Generating answer attempt {attempt}/{max_retries}")
            try:
                try:
                    answer_obj = await self.indexer.query(query_text, **query_kwargs)
                except QueryFailedError as e:
                    service_failed = True
                    failure_message = str(e)
                    logger.warning(f"Attempt {attempt}: 查詢失敗（{describe_service_failure(failure_message)}）")
                    continue

                # LightRAG 在 LLM 呼叫失敗（503 過載、404 模型不存在、配額用盡）時
                # 會吞掉例外並回傳 None，需與「回答缺少引用」區分開來
                if answer_obj is None:
                    service_failed = True
                    logger.warning(f"Attempt {attempt}: LLM 未回傳任何內容（模型服務錯誤、配額或模型名稱無效）。")
                    continue

                full_answer = ""
                if inspect.isasyncgen(answer_obj):
                    async for chunk in answer_obj:
                        full_answer += chunk
                elif inspect.isgenerator(answer_obj):
                    for chunk in answer_obj:
                        full_answer += chunk
                else:
                    full_answer = str(answer_obj)

                if not full_answer.strip():
                    service_failed = True
                    logger.warning(f"Attempt {attempt}: LLM 回傳空白內容。")
                    continue

                full_answer = expand_citation_groups(full_answer)
                # 以下每個 continue 都是「回答未通過引用驗證」；通過時在 break 前重設
                citation_failed = True

                if "I'm not able to provide an answer to that question" in full_answer:
                    logger.warning(f"Attempt {attempt}: 無法建構查詢上下文；傳回空結果。無法回答這個問題。")
                    await self.indexer.invalidate_query_cache(query_text)
                    continue
                
                # 【判定一：無 References 區塊】
                ref_match = self.ref_block_pattern.search(full_answer)
                if not ref_match:
                    logger.warning(f"Attempt {attempt}: 找不到 References 區塊，判定為無引用回答。")
                    await self.indexer.invalidate_query_cache(query_text)
                    continue
                
                # 取得乾淨內文並分析內文中出現的標籤
                cleaned_answer = re.split(r'###\s*(References|參考|参考)s?', full_answer, flags=re.IGNORECASE)[0].strip()
                in_text_tags = {int(m.group(1)) for m in re.finditer(r'\[(\d+)\]', cleaned_answer)}

                # 【判定二之一：內文含非數字引用】例如 [美光]，這類標記不指向任何來源
                bad_tags = self.non_numeric_tag_pattern.findall(cleaned_answer)
                if bad_tags:
                    logger.warning(f"Attempt {attempt}: 內文含無法驗證的非數字引用 {bad_tags[:5]}，判定為未驗證回答。")
                    await self.indexer.invalidate_query_cache(query_text)
                    continue

                # 解析 References 區塊，比對是否真的存在於內文中
                ref_block = ref_match.group(1).strip()
                ordered_items = []
                titles_to_find = set()
                
                for line in ref_block.split("\n"):
                    line = line.strip()
                    if not line:
                        continue
                    line_match = self.line_pattern.match(line)
                    if line_match:
                        old_id = int(line_match.group(1))
                        title = line_match.group(2).strip()
                        # 抽出 URL 作為比對鍵（容忍句號、Markdown 連結、URL 後接標題）；URL 內部的 _ 保留
                        title = extract_reference_target(title)
                        
                        if old_id in in_text_tags and title:
                            titles_to_find.add(title)
                            ordered_items.append((old_id, title))

                # 【判定二之二：內文引用編號不在 References 中】否則該標籤會被默默移除，句子變成無來源
                dangling = in_text_tags - {old_id for old_id, _ in ordered_items}
                if dangling:
                    logger.warning(f"Attempt {attempt}: 內文引用 {sorted(dangling)} 在 References 中找不到對應條目。")
                    await self.indexer.invalidate_query_cache(query_text)
                    continue

                # 【判定二：過濾後無任何有效引用標籤】
                if not titles_to_find or not in_text_tags:
                    logger.warning(f"Attempt {attempt}: 過濾後內文無任何有效引用標籤，判定為無事實根據回答。")
                    await self.indexer.invalidate_query_cache(query_text)
                    continue
                
                # 比對本地資料庫（使用快取儲存庫進行非阻塞檢索）
                title_to_info_map = await self.doc_repo.find_urls_by_titles(titles_to_find)
                
                # 檢查是否每一個被引用的文獻都在資料庫中找到了真實網址
                has_missing_url = False
                real_sources_map = {}
                
                for old_id, title in ordered_items:
                    info = title_to_info_map.get(title)
                    if info and info.get("url") and info.get("url") != "N/A":
                        real_sources_map[old_id] = info
                    else:
                        logger.warning(f"Attempt {attempt}: 引用標籤 [{old_id}] ({title}) 找不到真實網址資訊。")
                        has_missing_url = True
                        break
                
                # 【判定三：含有未驗證的幻覺引用】
                if has_missing_url:
                    logger.warning(f"Attempt {attempt}: 含有未驗證的幻覺引用。")
                    real_sources_map = {}
                    await self.indexer.invalidate_query_cache(query_text)
                    continue
                    
                logger.success(f"Attempt {attempt}: 文獻驗證完畢。")
                citation_failed = False
                break
                    
            except Exception as e:
                logger.error(f"Attempt {attempt} failed: {e}")
                if attempt >= max_retries:
                    raise HTTPException(status_code=500, detail="檢索與生成時發生連續錯誤，請稍後再試。")

        if not real_sources_map:
            if service_failed:
                # 重試次數被服務錯誤吃掉時，使用者該做的是稍後再試，而不是改寫問題
                detail = describe_service_failure(failure_message)
                if citation_failed:
                    detail += "（其餘嘗試的回答未通過引用驗證）"
                raise HTTPException(status_code=502, detail=detail)
            raise HTTPException(status_code=500, detail="無法產生具備有效參考來源的回答，請調整您的問題或稍後再試。")
        
        # 標籤整理與過濾
        cleaned_answer = re.split(r'###\s*(References|參考|参考)s?', full_answer, flags=re.IGNORECASE)[0].strip()
        raw_matches = [int(match.group(1)) for match in re.finditer(r'\[(\d+)\]', cleaned_answer)]
        
        used_indices_in_text = []
        seen = set()
        for idx in raw_matches:
            if idx not in seen:
                seen.add(idx)
                used_indices_in_text.append(idx)
        
        index_mapping = {}
        used_sources = []
        new_idx = 1
        
        for old_id in used_indices_in_text:
            source_info = real_sources_map.get(old_id)
            if source_info:
                index_mapping[old_id] = new_idx
                used_sources.append(
                    SourceItem(
                        citation_id=new_idx,
                        doc_id=source_info.get("doc_id", ""),
                        url=source_info.get("url", ""),
                        title=source_info.get("title", "")
                    )
                )
                new_idx += 1
            else:
                index_mapping[old_id] = None
        
        # 替換內文中的舊標籤為新標籤
        def replace_citation_tag(match):
            old_id_match = int(match.group(1))
            mapped_new_id = index_mapping.get(old_id_match)
            return f"[{mapped_new_id}]" if mapped_new_id is not None else ""
            
        final_text_body = re.sub(r'\[(\d+)\]', replace_citation_tag, cleaned_answer)
        
        return SearchResponse(
            answer=final_text_body,
            used_sources=used_sources,
        )

    async def _retrieve_context_only(self, query_text: str, query_kwargs: dict) -> SearchResponse:
        """only_need_context=True：只回傳檢索到的上下文，不呼叫 LLM 生成回答。

        引用驗證是為了攔截 LLM 生成內容中的幻覺引用；上下文是檢索結果本身、不含任何生成的主張，
        也不會有 References 區塊，若照常驗證必定失敗（舊行為：此參數一律回 500）。
        """
        try:
            context = await self.indexer.query(query_text, **query_kwargs)
        except QueryFailedError as e:
            # 舊版這裡拿到 None 會誤報「找不到相關上下文」(404)
            raise HTTPException(status_code=502, detail=describe_service_failure(str(e)))
        if inspect.isasyncgen(context):
            context = "".join([chunk async for chunk in context])
        elif inspect.isgenerator(context):
            context = "".join(context)
        if not context or not str(context).strip():
            raise HTTPException(status_code=404, detail="找不到與此問題相關的圖譜上下文。")
        return SearchResponse(answer=str(context), used_sources=[])


def get_search_service(
    doc_repo: DocumentRepository = Depends(get_document_repository),
    indexer: GraphIndexer = Depends(get_indexer)
) -> SearchService:
    return SearchService(doc_repo, indexer)