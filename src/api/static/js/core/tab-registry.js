/**
 * Tab 切換工具（工廠函式）。
 * 由呼叫端注入 tab 清單，切換時更新按鈕樣式與容器顯示，並觸發各 view 註冊的 onActivate hook。
 * 搜尋頁無 tab 不使用；管理中心用 createTabRegistry(ADMIN_TABS) 建立實例。
 */
import { TAB_ACTIVE_CLASS, TAB_INACTIVE_CLASS } from '../config.js';
import { store } from './store.js';

export function createTabRegistry(tabs) {
    const activateHooks = {};

    return {
        register(tabId, hook) {
            activateHooks[tabId] = hook;
        },

        async activate(tabId) {
            const tab = tabs.find(t => t.id === tabId);
            if (!tab) return;

            store.activeTab = tabId;
            tabs.forEach(t => {
                const btn = document.getElementById(t.btnId);
                const container = document.getElementById(t.containerId);
                if (btn) btn.className = (t.id === tabId) ? TAB_ACTIVE_CLASS : TAB_INACTIVE_CLASS;
                if (container) container.classList.toggle('hidden', t.id !== tabId);
            });

            const hook = activateHooks[tabId];
            if (hook) await hook();
        },
    };
}