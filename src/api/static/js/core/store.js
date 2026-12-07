/**
 * 輕量全域狀態容器（僅存放 UI 層共享狀態）
 */
export const store = {
    panelState: 'normal',   // normal / large / hidden
    activeTab: 'chat',
    graphMode: 'core',      // core / full
    graphData: null,
    entities: [],
};
