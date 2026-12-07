/**
 * 資料擷取 View：資料來源面板 + 執行擷取按鈕。
 * Job 監控由 components/job-monitor.js 負責，完成時回呼 handleJobCompleted。
 */
import { api } from '../core/api-client.js';
import { EventBus, EVENTS } from '../core/event-bus.js';
import { escapeHtml, toast } from '../core/ui-utils.js';

export function initIngestView(tabRegistry) {
    const triggerBtn = document.getElementById('ingest-trigger-btn');
    const refreshSourcesBtn = document.getElementById('ingest-refresh-sources-btn');
    const sourceListEl = document.getElementById('ingest-source-list');

    let isLoading = false;

    function renderSources(data) {
        const rss = data.rss_feeds || [];
        const csv = data.csv_files || [];
        const seedCount = data.seed_entity_count || 0;
        const hasSources = Boolean(data.has_sources);

        let html = '';
        if (rss.length === 0 && csv.length === 0) {
            html += `
                <div class="text-[10px] text-amber-400/90 leading-relaxed">
                    ⚠️ 目前沒有設定任何資料來源。請在 <code>settings.yaml</code> 的
                    <code>scrapers.rss_feeds</code> / <code>scrapers.csv_files</code> 中設定。
                </div>
            `;
        } else {
            if (rss.length > 0) {
                html += `<div class="text-[10px] text-gray-500 font-semibold">RSS Feeds (${rss.length})</div>`;
                html += rss.map(url => `<div class="text-[10px] text-gray-300 truncate">• ${escapeHtml(url)}</div>`).join('');
            }
            if (csv.length > 0) {
                html += `<div class="text-[10px] text-gray-500 font-semibold ${rss.length ? 'mt-1' : ''}">CSV 檔案 (${csv.length})</div>`;
                html += csv.map(path => `<div class="text-[10px] text-gray-300 truncate">• ${escapeHtml(path)}</div>`).join('');
            }
        }
        html += `
            <div class="mt-2 text-[10px] text-gray-500">
                Seed 實體數量: <span class="text-tech-cyan font-semibold">${seedCount}</span>
            </div>
        `;

        sourceListEl.innerHTML = html;
        triggerBtn.disabled = !hasSources || isLoading;
        triggerBtn.title = hasSources
            ? '執行背景擷取 pipeline'
            : '未設定資料來源，無法執行擷取';
    }

    async function loadSources() {
        sourceListEl.innerHTML = `
            <div class="text-center text-[10px] text-tech-cyan/50 py-2 animate-pulse">
                讀取來源設定中...
            </div>
        `;
        try {
            const data = await api.getIngestSources();
            renderSources(data);
        } catch (error) {
            sourceListEl.innerHTML = `
                <div class="text-[10px] text-red-400/90">
                    讀取來源失敗: ${escapeHtml(error.userMessage || error.message)}
                </div>
            `;
            triggerBtn.disabled = true;
        }
    }

    async function handleTrigger() {
        if (isLoading) return;
        isLoading = true;
        triggerBtn.disabled = true;
        triggerBtn.innerText = '擷取已排入...';

        let triggered = false;
        try {
            const data = await api.triggerIngest();
            triggered = true;
            toast('擷取工作已啟動，請稍候。', 'success');
            if (data.job_id) {
                EventBus.emit(EVENTS.INGEST_STARTED, data.job_id);
            }
        } catch (error) {
            toast('觸發失敗：' + (error.userMessage || error.message), 'error');
        } finally {
            isLoading = false;
            triggerBtn.innerText = '⚡ 執行擷取';
            if (!triggered) {
                // 觸發失敗：立即依來源狀態復原按鈕
                loadSources();
            }
            // 觸發成功：保持 disabled，待 job 完成（handleJobCompleted）時再復原，避免重複觸發
        }
    }

    triggerBtn.addEventListener('click', handleTrigger);
    refreshSourcesBtn.addEventListener('click', loadSources);

    /**
     * 任一 job 完成時的處理（由 job-monitor 回呼）：
     * 顯示結果 → 通知圖譜/實體自動刷新。
     */
    function handleJobCompleted(job) {
        if (job.status === 'succeeded') {
            toast(`擷取完成：${job.parsed} 筆解析 / ${job.valid} 筆有效。`, 'success');
        } else {
            toast(`擷取失敗：${job.reason || '未知原因'}`, 'error');
        }
        // 重新讀取來源（seed entities 數量可能因擷取而增加），並依最新狀態重設按鈕
        loadSources();
        EventBus.emit(EVENTS.INGEST_COMPLETED, job);
    }

    // 切換至本 tab 時重新讀取來源設定
    tabRegistry.register('ingest', loadSources);

    return { handleJobCompleted };
}
