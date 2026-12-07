/**
 * 系統主入口（檢索頁）：
 * 初始化 AI 檢索 View 與 3D 圖譜控制器，並負責面板尺寸、狀態燈與圖譜搜尋框。
 * 管理類功能（知識實體管理 / 資料擷取 / 來源與 Seed）已移至管理中心 /graph-view/admin.html。
 */
import { GraphController } from './controllers/graph-controller.js';
import { initChatView } from './views/chat-view.js';
import { store } from './core/store.js';
import { PANEL_WIDTHS } from './config.js';
import { toast } from './core/ui-utils.js';

let currentPanelState = store.panelState;

// ==================== DOM 元素宣告 ====================
const panel = document.getElementById('left-panel');
const graphDiv = document.getElementById('3d-graph');
const showPanelBtn = document.getElementById('show-panel-btn');
const resizeBtn = document.getElementById('resize-btn');
const hidePanelBtn = document.getElementById('hide-panel-btn');
const nodeSearchInput = document.getElementById('nodeSearchInput');
const statusDot = document.getElementById('status-dot');
const graphModeToggle = document.getElementById('graph-mode-toggle');

// ==================== 面板狀態管理 (UI Controls) ====================
function setPanelState(state) {
    currentPanelState = state;
    store.panelState = state;
    let targetWidth = PANEL_WIDTHS.normal;

    if (state === 'hidden') {
        panel.style.display = 'none';
        showPanelBtn.style.display = 'block';
        targetWidth = PANEL_WIDTHS.hidden;
    } else if (state === 'large') {
        panel.style.display = 'flex';
        panel.style.width = '800px';
        showPanelBtn.style.display = 'none';
        targetWidth = PANEL_WIDTHS.large;
    } else {
        panel.style.display = 'flex';
        panel.style.width = `${PANEL_WIDTHS.normal}px`;
        showPanelBtn.style.display = 'none';
        targetWidth = PANEL_WIDTHS.normal;
    }

    graphDiv.style.left = `${targetWidth}px`;
    GraphController.resize(targetWidth);
}

function togglePanelSize() {
    if (currentPanelState === 'normal') {
        setPanelState('large');
    } else {
        setPanelState('normal');
    }
}

// ==================== 右側圖譜搜尋事件 ====================
async function handleNodeSearch(event) {
    if (event.key === 'Enter') {
        const keyword = nodeSearchInput.value;
        const count = await GraphController.searchNodes(keyword);
        if (keyword.trim() && count > 0) {
            GraphController.focusOnHighlightedNodes();
        }
        // 核心視圖下 0 命中時 searchNodes 已自動切換至全圖
        if (graphModeToggle) {
            graphModeToggle.innerText = GraphController.currentMode === 'full' ? '顯示全部' : '核心視圖';
        }
    }
}

// ==================== 圖譜顯示範圍切換（核心視圖 / 顯示全部） ====================
async function handleGraphModeToggle() {
    if (!graphModeToggle) return;
    const next = GraphController.currentMode === 'full' ? 'core' : 'full';
    graphModeToggle.disabled = true;
    graphModeToggle.innerText = '載入中...';
    try {
        await GraphController.setMode(next);
        graphModeToggle.innerText = next === 'full' ? '顯示全部' : '核心視圖';
    } catch (e) {
        toast('切換圖譜失敗：' + e.message, 'error');
        graphModeToggle.innerText = GraphController.currentMode === 'full' ? '顯示全部' : '核心視圖';
    } finally {
        graphModeToggle.disabled = false;
    }
}

// ==================== 初始化與事件註冊 ====================
window.onload = async () => {
    // --- 1. 初始化 AI 檢索 View ---
    initChatView();

    // --- 2. 預取圖譜資料 + 連線檢查（首屏不渲染 3D，由 GraphController.prefetch 完成） ---
    GraphController.init(
        '3d-graph',
        () => {
            statusDot.classList.replace('bg-red-500', 'bg-green-500');
            statusDot.title = "連線狀態：已連接";
        },
        (errorMsg) => {
            console.error(errorMsg);
            toast(errorMsg, 'error');
        }
    );

    // --- 3. 面板按鈕控制事件 ---
    showPanelBtn.onclick = () => setPanelState('normal');
    resizeBtn.onclick = togglePanelSize;
    hidePanelBtn.onclick = () => setPanelState('hidden');

    // --- 3.5 首屏「瀏覽圖譜」按鈕：不搜尋也能主動開啟圖譜 ---
    const browseGraphBtn = document.getElementById('browse-graph-btn');
    if (browseGraphBtn) {
        browseGraphBtn.addEventListener('click', async () => {
            browseGraphBtn.disabled = true;
            try {
                const ok = await GraphController.activate();
                if (!ok) toast('圖譜啟動失敗，請確認後端連線', 'error');
            } finally {
                browseGraphBtn.disabled = false;
            }
        });
    }

    // --- 4. 右側圖譜搜尋 (僅在按 Enter 時觸發) ---
    nodeSearchInput.addEventListener('keydown', handleNodeSearch);

    // --- 5. 圖譜顯示範圍切換（核心視圖 / 顯示全部） ---
    if (graphModeToggle) {
        graphModeToggle.addEventListener('click', handleGraphModeToggle);
        graphModeToggle.innerText = '核心視圖';
    }

    // --- 6. RWD 視窗大小重置事件 ---
    window.addEventListener('resize', () => {
        let targetWidth = PANEL_WIDTHS.normal;
        if (currentPanelState === 'hidden') targetWidth = PANEL_WIDTHS.hidden;
        else if (currentPanelState === 'large') targetWidth = PANEL_WIDTHS.large;
        GraphController.resize(targetWidth);
    });
};