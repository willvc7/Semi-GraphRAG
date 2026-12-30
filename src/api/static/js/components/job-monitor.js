/**
 * Job 監控元件：渲染最近擷取工作清單，於工作執行中自動輪詢狀態，
 * 偵測由 active → terminal 的轉換並通知 onJobCompleted。
 */
import { api } from '../core/api-client.js';
import { EventBus, EVENTS } from '../core/event-bus.js';
import { POLL_INTERVAL_MS, JOB_MAX_VISIBLE } from '../config.js';
import { escapeHtml, formatTime } from '../core/ui-utils.js';

const STATUS_META = {
    queued: { label: '排隊中', cls: 'bg-gray-700 text-gray-300 border-gray-500/50', pulse: true },
    running: { label: '執行中', cls: 'bg-tech-cyan/10 text-tech-cyan border-tech-cyan/50', pulse: true },
    succeeded: { label: '完成', cls: 'bg-emerald-900/30 text-emerald-300 border-emerald-500/50', pulse: false },
    failed: { label: '失敗', cls: 'bg-red-900/30 text-red-300 border-red-500/50', pulse: false },
};

function statusBadge(status) {
    const meta = STATUS_META[status] || STATUS_META.queued;
    const pulse = meta.pulse ? ' animate-pulse' : '';
    return `<span class="inline-flex items-center px-2 py-0.5 rounded text-[10px] font-semibold border ${meta.cls}${pulse}">${meta.label}</span>`;
}

export function initJobMonitor({ onJobCompleted }) {
    const listEl = document.getElementById('job-list-container');
    const refreshBtn = document.getElementById('job-refresh-btn');

    let pollTimer = null;
    const activeIds = new Set();

    const isActive = j => j.status === 'queued' || j.status === 'running';

    function renderJobs(jobs) {
        // 偵測完成轉換：曾在 active 集合、現在已結束
        const completed = jobs.filter(j => activeIds.has(j.job_id) && !isActive(j));
        // 追蹤中但不在清單裡的要留著：這份清單可能是在該工作提交之前就發出的請求
        completed.forEach(j => activeIds.delete(j.job_id));
        jobs.filter(isActive).forEach(j => activeIds.add(j.job_id));
        if (typeof onJobCompleted === 'function') completed.forEach(onJobCompleted);

        if (!jobs || jobs.length === 0) {
            listEl.innerHTML = `
                <div class="text-center text-xs text-gray-500 py-6">
                    尚未執行任何擷取工作
                </div>
            `;
            return;
        }

        listEl.innerHTML = jobs.slice(0, JOB_MAX_VISIBLE).map(job => {
            const stats = job.parsed > 0 || job.valid > 0
                ? `<span class="text-tech-cyan/80">解析 ${job.parsed} / 有效 ${job.valid}</span>`
                : '';
            const reason = job.status === 'failed' && job.reason
                ? `<div class="text-[10px] text-red-400/90 mt-1 break-all">${escapeHtml(job.reason)}</div>`
                : '';
            return `
                <div class="bg-black/40 border border-gray-800 rounded p-2.5">
                    <div class="flex items-center justify-between gap-2">
                        ${statusBadge(job.status)}
                        <span class="text-[10px] text-gray-500 font-mono truncate" title="${escapeHtml(job.job_id)}">#${escapeHtml(job.job_id.slice(0, 8))}</span>
                    </div>
                    <div class="flex items-center justify-between mt-1.5 text-[10px] text-gray-400">
                        <span>${escapeHtml(job.kind)}</span>
                        ${stats}
                    </div>
                    ${reason}
                    <div class="mt-1 text-[9px] text-gray-600">
                        ${escapeHtml(formatTime(job.created_at))}${job.finished_at ? ' → ' + escapeHtml(formatTime(job.finished_at)) : ''}
                    </div>
                </div>
            `;
        }).join('');
    }

    async function refreshJobs() {
        try {
            const jobs = await api.listJobs();
            renderJobs(jobs);
            startPollingIfNeeded(jobs);
        } catch (error) {
            console.error('Failed to list jobs:', error);
        }
    }

    function startPollingIfNeeded(jobs) {
        const hasActive = jobs.some(isActive);
        if (hasActive && !pollTimer) {
            pollTimer = setInterval(poll, POLL_INTERVAL_MS);
        } else if (!hasActive && pollTimer) {
            clearInterval(pollTimer);
            pollTimer = null;
        }
    }

    async function poll() {
        try {
            const jobs = await api.listJobs();
            renderJobs(jobs);
            if (!jobs.some(isActive)) {
                clearInterval(pollTimer);
                pollTimer = null;
            }
        } catch (error) {
            console.error('Failed to poll jobs:', error);
        }
    }

    refreshBtn.addEventListener('click', refreshJobs);

    // 新工作啟動時（手動觸發 / CSV 上傳）立即刷新並開始輪詢。
    // 先登記 job_id：很快就結束的工作在第一次查詢時已是終態，不登記就不會觸發 onJobCompleted，
    // 「執行擷取」按鈕會一直停用、也沒有結果提示
    EventBus.on(EVENTS.INGEST_STARTED, jobId => {
        activeIds.add(jobId);
        refreshJobs();
    });

    // 初次載入時若後端已有進行中的 job，直接開始輪詢
    refreshJobs();

    return { refresh: refreshJobs };
}
