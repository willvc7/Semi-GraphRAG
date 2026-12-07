/**
 * 全域常數集中管理
 */
export const API_BASE = '/api/v1';

export const POLL_INTERVAL_MS = 2000;

export const JOB_MAX_VISIBLE = 20;

export const PANEL_WIDTHS = {
    normal: 420,
    large: 800,
    hidden: 0,
};

export const TAB_ACTIVE_CLASS = 'flex-1 py-2 text-center text-tech-cyan border-b-2 border-tech-cyan focus:outline-none transition-all duration-150';
export const TAB_INACTIVE_CLASS = 'flex-1 py-2 text-center text-gray-400 hover:text-tech-cyan focus:outline-none transition-all duration-150';

/**
 * 管理中心 Tab 唯一真相來源：新增/調整 tab 只需改這裡。
 * 由 core/tab-registry.js 的 createTabRegistry(ADMIN_TABS) 負責切換，
 * 各 view 不得自行操作 tab 樣式。
 */
export const ADMIN_TABS = [
    { id: 'entities', label: '知識實體管理', btnId: 'tab-entities-btn', containerId: 'entities-container' },
    { id: 'ingest', label: '資料擷取', btnId: 'tab-ingest-btn', containerId: 'ingest-container' },
    { id: 'settings', label: '來源與 Seed', btnId: 'tab-settings-btn', containerId: 'settings-container' },
];