/**
 * AI 智慧檢索 View：搜尋表單、參數設定、結果渲染（由原 app.js 檢索邏輯遷移）。
 */
import { api } from '../core/api-client.js';
import { GraphController } from '../controllers/graph-controller.js';

export function initChatView() {
    const searchForm = document.getElementById('search-form');
    const searchInput = document.getElementById('searchInput');
    const errorBox = document.getElementById('errorBox');
    const loadingIndicator = document.getElementById('loading');
    const resultsArea = document.getElementById('resultsArea');
    const answerContent = document.getElementById('answerContent');

    // === 參數設定與滑桿相關 DOM 元素 ===
    const toggleSettingsBtn = document.getElementById('toggle-settings-btn');
    const settingsContent = document.getElementById('settings-content');
    const settingsArrow = document.getElementById('settings-arrow');
    const tempSlider = document.getElementById('param-temp');
    const tempVal = document.getElementById('temp-val');

    function showError(msg) {
        console.error(msg);
        errorBox.innerText = msg;
        errorBox.classList.remove('hidden');
    }

    function clearError() {
        errorBox.innerText = '';
        errorBox.classList.add('hidden');
    }

    async function handleAISearchSubmit(event) {
        event.preventDefault(); // 阻止表單重整網頁

        const query = searchInput.value.trim();
        if (!query) return;

        clearError();
        loadingIndicator.classList.remove('hidden');
        resultsArea.classList.add('hidden');

        try {
            const options = {};

            // 獲取 searchMode
            const searchModeSelect = document.getElementById('searchMode');
            if (searchModeSelect.value) {
                options.mode = searchModeSelect.value;
            }

            const data = await api.search({ query, ...options });

            const cleanAnswer = data.answer.trim();

            // 步驟 1. 先將 Markdown 轉換成 HTML
            const rawHtml = marked.parse(cleanAnswer);

            // 步驟 2. 先進行 DOMPurify 消毒防毒
            let safeHtml = DOMPurify.sanitize(rawHtml, {
                ALLOWED_TAGS: ['p', 'div', 'span', 'h3', 'strong', 'em', 'ul', 'ol', 'li', 'br', 'a'],
                ALLOWED_ATTR: ['href', 'target', 'title', 'class']
            });

            // 步驟 3. 在消毒後的安全 HTML "內文" 中，精準植入引用超連結
            if (data.used_sources && data.used_sources.length > 0) {
                data.used_sources.forEach(src => {
                    const regex = new RegExp('\\\\*\\[\\s*' + src.citation_id + '\\s*\\\\*\\]', 'g');

                    // 替換成內嵌超連結 (帶有完整 href、target 與 title)
                    safeHtml = safeHtml.replace(regex, `<a href="${src.url}" target="_blank" title="${src.title}">[${src.citation_id}]</a>`);
                });
            }

            // 步驟 4. 拼接底部的參考文獻區塊
            if (data.used_sources && data.used_sources.length > 0) {
                safeHtml += `<h3>參考文獻</h3><div class="flex flex-col gap-2 mt-2">`;
                data.used_sources.forEach(src => {
                    safeHtml += `
                        <a href="${src.url}" target="_blank" class="block p-2 bg-tech-cyan/10 border border-tech-cyan/30 rounded text-xs no-underline hover:bg-tech-cyan/20">
                            <span class="text-tech-cyan font-bold mr-1">[${src.citation_id}]</span> 
                            <span class="text-gray-300 hover:text-white">${src.title}</span>
                        </a>`;
                });
                safeHtml += `</div>`;
            }

            // 寫入渲染
            answerContent.innerHTML = safeHtml;
            resultsArea.classList.remove('hidden');
            resultsArea.classList.add('flex');

            // 5. 啟動圖譜模式（首屏未載入時首次搜尋才渲染）並結合答案高亮
            await GraphController.activate();
            const highlightCount = await GraphController.highlightFromAIResponse(cleanAnswer, query);
            if (highlightCount === 0) {
                answerContent.innerHTML = `
                    <div class="text-amber-400 bg-amber-900/20 border border-amber-500/40 rounded px-3 py-2 text-xs mb-3">
                        ⚠️ 圖譜中未找到與此問題相關的節點
                    </div>` + answerContent.innerHTML;
            }

        } catch (err) {
            showError("檢索失敗：" + (err.userMessage || err.message));
        } finally {
            loadingIndicator.classList.add('hidden');
        }
    }

    // 註冊 AI 提問 Form 提交事件 (A11y 支援)
    searchForm.addEventListener('submit', handleAISearchSubmit);

    // 參數設定面板摺疊按鈕事件
    if (toggleSettingsBtn && settingsContent && settingsArrow) {
        toggleSettingsBtn.addEventListener('click', () => {
            const isExpanded = toggleSettingsBtn.getAttribute('aria-expanded') === 'true';
            toggleSettingsBtn.setAttribute('aria-expanded', !isExpanded);

            if (isExpanded) {
                settingsContent.style.maxHeight = '0px';
                settingsContent.style.opacity = '0';
                settingsArrow.classList.remove('rotate-180');
            } else {
                settingsContent.style.maxHeight = settingsContent.scrollHeight + 'px';
                settingsContent.style.opacity = '1';
                settingsArrow.classList.add('rotate-180');
            }
        });
    }

    // 創意度滑桿即時更新事件
    if (tempSlider && tempVal) {
        tempSlider.addEventListener('input', (e) => {
            tempVal.textContent = e.target.value;
        });
    }
}
