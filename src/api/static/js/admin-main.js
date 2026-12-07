/**
 * 管理中心主入口：
 * 初始化子頁籤（createTabRegistry）、知識實體管理 / 資料擷取 / 來源與 Seed views，
 * 以及 CSV 上傳與 Job 監控元件。
 * 管理功能已由檢索頁移出，此頁不載入 3D 圖譜。
 */
import { initEntitiesView } from './views/entities-view.js';
import { initIngestView } from './views/ingest-view.js';
import { initSettingsView } from './views/settings-view.js';
import { initUploadZone } from './components/upload-zone.js';
import { initJobMonitor } from './components/job-monitor.js';
import { createTabRegistry } from './core/tab-registry.js';
import { ADMIN_TABS } from './config.js';
import { api } from './core/api-client.js';
import { toast } from './core/ui-utils.js';

const statusDot = document.getElementById('status-dot');

function markConnected() {
    statusDot.classList.replace('bg-red-500', 'bg-green-500');
    statusDot.title = "連線狀態：已連接";
}

window.onload = async () => {
    const tabRegistry = createTabRegistry(ADMIN_TABS);

    // --- 1. 初始化各 View / Component ---
    initEntitiesView(tabRegistry);
    const ingestView = initIngestView(tabRegistry);
    initSettingsView(tabRegistry);

    initUploadZone({ onJobStarted: () => {} });

    initJobMonitor({ onJobCompleted: ingestView.handleJobCompleted });

    // --- 2. 子頁籤按鈕綁定 ---
    ADMIN_TABS.forEach(tab => {
        const btn = document.getElementById(tab.btnId);
        if (btn) btn.addEventListener('click', () => tabRegistry.activate(tab.id));
    });

    // --- 3. 連線狀態檢查（首次成功呼叫即亮綠燈） ---
    try {
        await api.getAdminConfig();
        markConnected();
    } catch (error) {
        console.error('Failed to reach admin API:', error);
        toast('無法連線後端：' + (error.userMessage || error.message), 'error');
    }

    // --- 4. 預設進入實體管理 tab ---
    tabRegistry.activate('entities');
};