/**
 * 3D 圖譜渲染與控制模組
 * 由原 graph.js 重構：改吃 core/api-client 與 store，並新增 refresh() 支援擷取後自動更新。
 */
import { api } from '../core/api-client.js';
import { store } from '../core/store.js';
import { PANEL_WIDTHS } from '../config.js';
import { escapeHtml, toast } from '../core/ui-utils.js';

// 後端匯出回應的 warnings 代碼（graph_service.py）：圖仍可看，但內容不完整
const EXPORT_WARNINGS = {
    dynamic_graph_unavailable: '新聞抽取的動態圖譜暫時讀不到，目前只顯示產業本體，請稍後重新整理',
    relation_direction_unavailable: '無法還原關係方向，本次圖譜的動態關係不含方向',
};

function notifyExportWarnings(graphData) {
    for (const code of graphData.warnings || []) {
        toast(EXPORT_WARNINGS[code] || `圖譜資料不完整（${code}）`, 'error', 8000);
    }
}

let myGraph = null;
let isAutoRotating = true;
let highlightNodeIds = new Set();
let highlightNeighborNodeIds = new Set();
let highlightLinkIds = new Set();
let primaryClusterNodeIds = new Set();
let secondaryClusterNodeIds = new Set();
let searchCenterCache = { x: 0, y: 0, z: 0, count: 0 };
let rotationResumeTimer = null;
let currentMode = 'core';
const COMPACT_GRAPH_MAX_NODES = 250;
const DEFAULT_ORBIT_RADIUS = 300;
let orbitRadius = null; // 自動旋轉半徑；null = 下一幀依目前佈局重算

// schema 類型（src/indexer/schema.py）固定配色，顏色不隨資料載入順序改變；其他類型才動態配色
const typeColors = {
    category: '#8a2be2',
    company: '#00f0ff',
    technology: '#facc15',
    product: '#10b981',
    event: '#ff4d4d',
    location: '#f472b6',
};
const palette = ['#94a3b8', '#fb923c', '#a3e635', '#38bdf8'];
let colorIndex = 0;

/**
 * 依節點總數動態縮放節點半徑與文字，避免大圖節點過小、文字互相遮蔽。
 * 250 節點以內（核心視圖）固定倍率，間距由 applyForceLayout 拉開；全圖約 0.35 維持小而清晰的密集視圖。
 */
function getNodeScale() {
    if (!myGraph) return 1;
    const n = myGraph.graphData().nodes.length;
    if (n > COMPACT_GRAPH_MAX_NODES) return Math.max(0.35, 8 / Math.sqrt(Math.max(n, 1)));
    if (n > 64) return 1.1;
    return 1.4;
}

/** 把節點輕輕拉向原點的 d3 自訂力（相機環繞與取景都以原點為中心）。 */
function gravityForce(strength) {
    let nodes = [];
    const force = alpha => {
        const k = strength * alpha;
        nodes.forEach(node => {
            node.vx -= (node.x || 0) * k;
            node.vy -= (node.y || 0) * k;
            node.vz -= (node.z || 0) * k;
        });
    };
    force.initialize = list => { nodes = list; };
    return force;
}

/**
 * 相機要退多遠，才能把這些節點（以 center 為中心）放進畫面。
 * 取第 90 百分位的半徑，避免少數離群節點把其他節點縮成一小團。
 */
function fitDistance(nodes, center, margin = 1.45) {
    const radii = nodes
        .filter(node => Number.isFinite(node.x))
        .map(node => Math.hypot(node.x - center.x, node.y - center.y, node.z - center.z))
        .sort((a, b) => a - b);
    if (radii.length === 0) return 0;
    const radius = radii[Math.floor((radii.length - 1) * 0.9)];
    const halfFov = (myGraph.camera().fov / 2) * (Math.PI / 180);
    return (radius * margin) / Math.tan(halfFov);
}

/**
 * 挑一個「節點在畫面上最不重疊」的觀看方向：試 36 個水平角度 × 5 個上下傾角，
 * 依透視投影比較節點兩兩距離不足的程度。回傳從 center 指向相機的單位向量。
 */
function leastOverlapDirection(nodes, center, distance) {
    const MIN_GAP = 40; // 約等於節點直徑加上標籤高度
    let best = { direction: { x: 0, y: 0, z: 1 }, penalty: Infinity };
    for (const tilt of [0, 15, -15, 30, -30]) {
        const pitch = (tilt * Math.PI) / 180;
        for (let step = 0; step < 36; step++) {
            const yaw = (step * Math.PI) / 18;
            const [sy, cy, sp, cp] = [Math.sin(yaw), Math.cos(yaw), Math.sin(pitch), Math.cos(pitch)];
            const points = nodes.map(node => {
                const [x, y, z] = [node.x - center.x, node.y - center.y, node.z - center.z];
                const depth = x * cp * sy + y * sp + z * cp * cy; // 越大越靠近相機
                const zoom = distance / Math.max(distance - depth, distance * 0.2);
                return [(x * cy - z * sy) * zoom, (-x * sp * sy + y * cp - z * sp * cy) * zoom];
            });
            let penalty = 0;
            for (let i = 0; i < points.length; i++) {
                for (let j = i + 1; j < points.length; j++) {
                    const gap = Math.hypot(points[i][0] - points[j][0], points[i][1] - points[j][1]);
                    if (gap < MIN_GAP) penalty += (MIN_GAP - gap) ** 2;
                }
            }
            if (penalty < best.penalty) best = { direction: { x: cp * sy, y: sp, z: cp * cy }, penalty };
        }
    }
    return best.direction;
}

function isLargeGraph() {
    return myGraph ? myGraph.graphData().nodes.length > 250 : false;
}

function getTypeColor(type) {
    const t = type || 'default';
    if (!typeColors[t]) {
        typeColors[t] = palette[colorIndex % palette.length];
        colorIndex++;
    }
    return typeColors[t];
}

/**
 * 解析連線端點 ID（ForceGraph 可能將 source/target 指向節點物件或字串）
 */
function resolveLinkEndpoint(link) {
    return {
        source: (link.source && link.source.id !== undefined) ? link.source.id : link.source,
        target: (link.target && link.target.id !== undefined) ? link.target.id : link.target
    };
}

/**
 * 全圖模式預設隱藏孤立節點（沒有任何連線的節點）。
 * 約 1/4 的抽取實體只被提及、沒有抽出關係（見 docs/graph-audit/isolated-nodes.md），
 * 在 3D 圖上只是散落的點；隱藏後畫面聚焦在有關係的節點。
 * 搜尋或 AI 回答提到被隱藏的節點時，再把命中的節點加回圖上（revealIsolatedMatches）。
 */
let hiddenIsolatedNodes = [];

function toRenderData(graphData) {
    if (currentMode !== 'full') {
        hiddenIsolatedNodes = [];
        return graphData;
    }
    const connected = new Set();
    (graphData.links || []).forEach(link => {
        const { source, target } = resolveLinkEndpoint(link);
        connected.add(source);
        connected.add(target);
    });
    const visible = [];
    hiddenIsolatedNodes = [];
    graphData.nodes.forEach(node => (connected.has(node.id) ? visible : hiddenIsolatedNodes).push(node));
    return { ...graphData, nodes: visible };
}

/**
 * 等節點的 3D 物件與座標就緒。graphData() 之後 3d-force-graph 是非同步建立的，
 * 立刻高亮會什麼都沒套用、相機也算不出聚焦位置。
 */
async function waitForNodeObjects() {
    const deadline = Date.now() + 5000;
    while (Date.now() < deadline) {
        const { nodes } = myGraph.graphData();
        if (nodes.every(node => node.__solidObj && Number.isFinite(node.x))) return;
        await new Promise(resolve => setTimeout(resolve, 30));
    }
}

/**
 * text 是否提到 alias。英數邊界要完整，否則「TEL」會命中「Intel」、「4nm」會命中「1.4nm」。
 */
function mentionsAlias(text, alias) {
    const isWord = ch => ch !== undefined && /[a-z0-9]/.test(ch);
    const startsWithDigit = /[0-9]/.test(alias[0]);
    for (let i = text.indexOf(alias); i !== -1; i = text.indexOf(alias, i + 1)) {
        const before = text[i - 1];
        const cutsStart = isWord(alias[0]) && (isWord(before) || (startsWithDigit && before === '.'));
        const cutsEnd = isWord(alias[alias.length - 1]) && isWord(text[i + alias.length]);
        if (!cutsStart && !cutsEnd) return true;
    }
    return false;
}

/**
 * 找出 query / answer 指到此節點的別名（後端由別名表附上，例如 Google 的「谷歌」）；沒有則回傳 null。
 * 重複節點合併後只剩主名稱，但使用者與 AI 回答仍會用舊名稱。
 */
function findAlias(node, q, a) {
    const aliases = (node.aliases || []).map(alias => alias.toLowerCase());
    return aliases.find(alias => alias === q)
        || aliases.find(alias => (q && mentionsAlias(q, alias)) || (a && mentionsAlias(a, alias)))
        || aliases.find(alias => q && alias.startsWith(q) && mentionsAlias(alias, q)) // 右上搜尋框只輸入別名的開頭；不比對中段，否則「聯電」會命中「群聯電子」
        || null;
}

/**
 * 把名稱被 query / answer 提到的隱藏孤立節點加回圖上，回傳加回的數量。
 */
function revealIsolatedMatches(query, answerText) {
    if (!myGraph || hiddenIsolatedNodes.length === 0) return 0;
    const q = (query || '').trim().toLowerCase();
    const a = (answerText || '').toLowerCase();
    if (!q && !a) return 0;
    const matched = hiddenIsolatedNodes.filter(node => {
        const name = (node.name || '').toLowerCase();
        if (name.length < 2) return false;
        return (q && (q.includes(name) || name.includes(q))) || (a && a.includes(name)) || findAlias(node, q, a);
    });
    if (matched.length === 0) return 0;
    const ids = new Set(matched.map(n => n.id));
    hiddenIsolatedNodes = hiddenIsolatedNodes.filter(n => !ids.has(n.id));
    const { nodes, links } = myGraph.graphData();
    myGraph.graphData({ nodes: [...nodes, ...matched], links });
    return matched.length;
}

/**
 * 判斷 text 是否包含 name 的任一 ≥3 字元子字串（CJK 無斷詞，需用字元層級比對部分名稱/別名，
 * 例如「海力士」⊂「SK海力士」；長度門檻 3 可避開「力士」這類 2 字元巧合子字串）。
 * 同時要求該子字串在圖譜中「夠獨特」（僅 ≤2 個節點名稱包含），
 * 以避免「半導體」「記憶體」這類泛用字尾把整批公司誤命中。
 */
let aliasSubCount = new Map();

function buildAliasSubCount(nodes) {
    const map = new Map();
    nodes.forEach(node => {
        const name = (node.name || '').toLowerCase();
        if (name.length < 3) return;
        for (let i = 0; i <= name.length - 3; i++) {
            for (let j = i + 3; j <= name.length; j++) {
                const sub = name.slice(i, j);
                map.set(sub, (map.get(sub) || 0) + 1);
            }
        }
    });
    return map;
}

/**
 * 找出 name 中「出現在 text 內且夠獨特」的最長子字串；找不到回傳 null。
 */
function getAliasSubstr(text, name) {
    if (!text || !name || name.length < 3) return null;
    let best = null;
    for (let i = 0; i <= name.length - 3; i++) {
        for (let j = i + 3; j <= name.length; j++) {
            const sub = name.slice(i, j);
            if (text.includes(sub) && (aliasSubCount.get(sub) || 0) <= 2 && (!best || sub.length > best.length)) {
                best = sub;
            }
        }
    }
    return best;
}

/**
 * 依目前節點數動態設定力導向佈局參數。
 * 3d-force-graph 預設（charge -60、link 距離 30、alphaDecay 0.0228）只適合小圖，
 * 圖譜逾數百節點後模擬會在展開前就凍結，導致所有節點擠成一顆球。
 * 此處加大斥力、拉長連線、延長模擬壽命。
 */
function applyForceLayout(g) {
    const nodeCount = g.graphData().nodes.length;

    // d3AlphaMin 讓引擎在 alpha 低於門檻時自動停止（真正定穩），而非固定 tick 數中途凍結；
    // 小圖（核心視圖）用較快衰減快速定穩，大圖維持慢衰減讓力導向有足夠 ticks 展開。
    const compact = nodeCount <= COMPACT_GRAPH_MAX_NODES;
    if (compact) {
        // 先在背景算完大部分佈局再顯示：聚焦相機要用節點位置，佈局還在展開時算出來的距離會偏近
        g.d3AlphaDecay(0.02)
            .d3VelocityDecay(0.3)
            .d3AlphaMin(0.01)
            .warmupTicks(200)
            .cooldownTicks(300);
    } else {
        g.d3AlphaDecay(0.006)
            .d3VelocityDecay(0.3)
            .d3AlphaMin(0.01)
            .warmupTicks(60)
            .cooldownTicks(600);
    }

    // 小圖節點大（半徑約 8–9），連線要明顯長於節點直徑、斥力要夠，標籤才不會疊在一起
    g.d3Force('charge').strength(compact ? -320 : -(80 + nodeCount * 0.15));
    // 限制小圖的斥力作用距離，再加上往中心的弱引力：沒有連線的節點才不會被推到很遠，
    // 否則相機要跟著退遠，中間的主圖會縮成一小團
    g.d3Force('charge').distanceMax(compact ? 320 : Infinity);
    g.d3Force('gravity', compact ? gravityForce(0.06) : null);
    g.d3Force('link').distance(compact ? 90 : 35 + Math.min(80, nodeCount * 0.04));
    orbitRadius = null;

    // 佈局定穩後不調整相機：維持使用者所見的初始視角
    g.onEngineStop(() => { /* 刻意留空：禁止 zoomToFit，避免視角自動縮放 */ });

    return g;
}

export const GraphController = {
    _containerId: '3d-graph',
    _onConnected: null,
    _onError: null,

    /**
     * 綁定回呼並預取 core 圖譜資料（首屏連線檢查，不渲染）。
     */
    init(containerId, onConnectedCallback, onErrorCallback) {
        this._containerId = containerId || this._containerId;
        this._onConnected = onConnectedCallback || null;
        this._onError = onErrorCallback || null;
        return this.prefetch();
    },

    /**
     * 預取 core 圖譜資料存入 store，作為首屏連線檢查（不渲染 3D）。
     * @returns {Promise<object|null>} 成功回傳資料，失敗回傳 null
     */
    async prefetch() {
        try {
            currentMode = 'core';
            store.graphMode = 'core';
            const graphData = await api.fetchGraph(currentMode);
            if (!graphData || !graphData.nodes) {
                this._onError?.("API 未回傳節點資料");
                return null;
            }
            store.graphData = graphData;
            notifyExportWarnings(graphData);
            this._onConnected?.();
            return graphData;
        } catch (err) {
            this._onError?.("圖譜資料預取失敗：" + err.message);
            return null;
        }
    },

    /**
     * 冪等初始化：圖譜已渲染則直接回傳 true；否則用已預取的資料（不足時重新抓取）渲染。
     */
    async ensureInit() {
        if (myGraph) return true;
        try {
            if (!store.graphData || !store.graphData.nodes) {
                await this.prefetch();
            }
            if (!store.graphData || !store.graphData.nodes) return false;
            this._render();
            await waitForNodeObjects();
            this.updateVisuals();
            this._onConnected?.();
            return true;
        } catch (err) {
            this._onError?.("圖譜初始化失敗：" + err.message);
            return false;
        }
    },

    /**
     * 啟動圖譜模式：確保圖譜渲染成功後，顯示圖譜畫布、切回左右分欄、顯示圖譜控制列。
     * @returns {Promise<boolean>} 圖譜是否成功啟動
     */
    async activate() {
        const ok = await this.ensureInit();
        if (!ok) return false;

        document.body.classList.remove('home-mode');
        const graphDiv = document.getElementById(this._containerId);
        const panel = document.getElementById('left-panel');
        const browseBtn = document.getElementById('browse-graph-btn');
        const modeToggle = document.getElementById('graph-mode-toggle');
        const nodeSearchWrap = document.getElementById('nodeSearchInput')?.closest('.relative');

        if (graphDiv) graphDiv.classList.remove('opacity-0', 'pointer-events-none');
        if (browseBtn) browseBtn.classList.add('hidden');
        if (modeToggle) modeToggle.classList.remove('hidden');
        if (nodeSearchWrap) nodeSearchWrap.classList.remove('hidden');
        if (panel) {
            panel.style.left = '';
            panel.style.width = `${PANEL_WIDTHS.normal}px`;
        }
        store.panelState = 'normal';
        this.resize(PANEL_WIDTHS.normal);
        return true;
    },

    /**
     * 實際建立 3D 圖譜（僅在 ensureInit 中呼叫一次）
     */
    _render() {
        const elem = document.getElementById(this._containerId);
        if (!elem) throw new Error("找不到圖譜容器");
        const graphData = store.graphData;

        myGraph = ForceGraph3D()(elem)
                .width(window.innerWidth - 420)
                .graphData(toRenderData(graphData))
                .nodeThreeObject(node => {
                    try {
                        const group = new THREE.Group();
                        const color = getTypeColor(node.entity_type);
                        const safeName = node.name || '未知節點';
                        const scale = getNodeScale();

                        // 1. 實心球體
                        const solidGeo = new THREE.SphereGeometry(6 * scale, 24, 24);
                        const solidMat = new THREE.MeshLambertMaterial({ color: color });
                        const solidSphere = new THREE.Mesh(solidGeo, solidMat);
                        group.add(solidSphere);

                        // 2. 虛線外環
                        const dashGeo = new THREE.SphereGeometry(5 * scale, 12, 12);
                        const edges = new THREE.EdgesGeometry(dashGeo);
                        const dashMat = new THREE.LineDashedMaterial({ color: 0x777777, dashSize: 1, gapSize: 1 });
                        const dashedSphere = new THREE.LineSegments(edges, dashMat);
                        dashedSphere.computeLineDistances();
                        group.add(dashedSphere);

                        // 3. 文字標籤
                        const sprite = new SpriteText(safeName);
                        sprite.fontFace = "'Microsoft JhengHei', Arial";
                        sprite.textHeight = 2.5 * scale;
                        sprite.position.y = 9 * scale;
                        sprite.color = '#ffffff';
                        sprite.backgroundColor = 'rgba(0, 0, 0, 0.6)';
                        sprite.borderColor = 'transparent';
                        sprite.borderWidth = 0;
                        sprite.padding = [3, 1.5];
                        sprite.borderRadius = 4;
                        sprite.material.depthTest = false;
                        sprite.renderOrder = 999;
                        group.add(sprite);

                        // 綁定動態變更參考
                        node.__solidObj = solidSphere;
                        node.__dashObj = dashedSphere;
                        node.__textObj = sprite;
                        return group;
                    } catch (e) {
                        console.error("渲染單一節點失敗", e);
                        return new THREE.Mesh(new THREE.BoxGeometry(1, 1, 1));
                    }
                })
                // 3d-force-graph 以 innerHTML 顯示 label；名稱來自 LLM 對新聞的抽取，必須跳脫
                .nodeLabel(node => escapeHtml(node.name))
                // 有向關係（後端已從原始抽取輸出還原方向）畫箭頭；對稱或方向未知的關係不畫
                // 箭頭放在連線中段：自訂節點球體不在 nodeVal 計算內，放在終點會被目標節點吞掉
                .linkDirectionalArrowLength(link => (link.directed ? 5 : 0))
                .linkDirectionalArrowRelPos(0.5)
                .linkLabel(link => escapeHtml((link.relations && link.relations.length ? link.relations.join(', ') : link.type) || ''))
                .linkColor(() => 'rgba(100, 200, 255, 0.5)')
                .linkWidth(() => 1.0)
                .backgroundColor('#020408');

            myGraph.scene().add(new THREE.AmbientLight(0xffffff, 0.6));
            const dirLight = new THREE.DirectionalLight(0xffffff, 0.8);
            dirLight.position.set(100, 200, 100);
            myGraph.scene().add(dirLight);

            applyForceLayout(myGraph);

            // 使用者拖曳/縮放圖譜時暫停自動旋轉，閒置 3 秒後恢復（避免相機打架）
            const pauseRotation = () => {
                isAutoRotating = false;
                if (rotationResumeTimer) { clearTimeout(rotationResumeTimer); rotationResumeTimer = null; }
            };
            const scheduleRotationResume = () => {
                if (rotationResumeTimer) { clearTimeout(rotationResumeTimer); }
                rotationResumeTimer = setTimeout(() => {
                    // 有高亮時不恢復旋轉，否則會把鏡頭從使用者正在看的節點拉回原點
                    isAutoRotating = highlightNodeIds.size === 0;
                    rotationResumeTimer = null;
                }, 3000);
            };
            elem.addEventListener('pointerdown', pauseRotation);
            elem.addEventListener('pointerup', scheduleRotationResume);
            elem.addEventListener('wheel', () => { pauseRotation(); scheduleRotationResume(); });

            this.updateVisuals();
            this.startAutoRotation();
    },

    /**
     * 重新抓取圖譜資料並重繪（擷取/實體異動後自動刷新，或切換核心/全圖模式）
     */
    async refresh(mode) {
        if (mode) {
            currentMode = mode;
            store.graphMode = mode;
        }
        const graphData = await api.fetchGraph(currentMode);
        if (!graphData || !graphData.nodes) {
            throw new Error("API 未回傳節點資料");
        }
        store.graphData = graphData;
        notifyExportWarnings(graphData);
        if (myGraph) {
            highlightNodeIds.clear();
            highlightNeighborNodeIds.clear();
            highlightLinkIds.clear();
            primaryClusterNodeIds.clear();
            secondaryClusterNodeIds.clear();
            searchCenterCache = { x: 0, y: 0, z: 0, count: 0 };
            isAutoRotating = true;
            myGraph.graphData(toRenderData(graphData));
            applyForceLayout(myGraph);
            await waitForNodeObjects();
            this.updateVisuals();
        }
        return graphData;
    },

    /**
     * 切換圖譜顯示範圍（core / full）
     */
    async setMode(mode) {
        return this.refresh(mode);
    },

    get currentMode() {
        return currentMode;
    },

    /**
     * 圖譜亮暗視覺效果
     */
    updateVisuals() {
        if (!myGraph) return;

        const isFiltering = highlightNodeIds.size > 0;
        const s = getNodeScale();
        const large = isLargeGraph();

        myGraph.graphData().nodes.forEach(node => {
            if (!node.__solidObj) return;

            const isMatched = highlightNodeIds.has(node.id);
            const isNeighbor = highlightNeighborNodeIds.has(node.id);
            const isSecondary = isFiltering && secondaryClusterNodeIds.has(node.id);

            // 決定該節點是否應該亮起（未搜尋時全亮；搜尋時主群集節點亮起，次要群集淡化保留）
            const isHigh = !isFiltering || isMatched || isNeighbor;

            node.__solidObj.visible = isHigh || isSecondary;
            node.__dashObj.visible = !isHigh && !isSecondary;

            if (!isFiltering) {
                // 1. 預設狀態 (未搜尋) — 幾何已含 scale（nodeThreeObject 以 6*s 建立），此處不再重複縮放
                node.__solidObj.scale.set(1, 1, 1);
                node.__dashObj.scale.set(1, 1, 1);
                node.__solidObj.material.color.set(getTypeColor(node.entity_type));
                node.__textObj.textHeight = (large ? 1.1 : 4.8) * s;
                node.__textObj.position.y = (large ? 7 : 10) * s;
                node.__textObj.color = '#ffffff';
                node.__textObj.backgroundColor = 'rgba(0, 0, 0, 0.6)';
                node.__textObj.material.opacity = large ? 0.35 : 1;

            } else if (isSecondary) {
                // 2. 次要群集節點：縮小、灰藍色調、文字半透明（保留可見但弱化）
                node.__solidObj.scale.set(0.7, 0.7, 0.7);
                node.__solidObj.material.color.set('#5b6773');
                node.__textObj.textHeight = 1.4 * s;
                node.__textObj.position.y = 7.5 * s;
                node.__textObj.color = 'rgba(160, 180, 200, 0.6)';
                node.__textObj.backgroundColor = 'rgba(15, 23, 42, 0.4)';
                node.__textObj.material.opacity = 0.55;

            } else if (isMatched) {
                // 3. 主搜尋命中節點：維持類別原色、縮放放大、字體加顯
                node.__solidObj.scale.set(1.5, 1.5, 1.5);
                node.__solidObj.material.color.set(getTypeColor(node.entity_type));
                node.__textObj.textHeight = 4 * s;
                node.__textObj.position.y = 11 * s;
                node.__textObj.color = '#ffffff';
                node.__textObj.backgroundColor = 'rgba(0, 0, 0, 0.85)';
                node.__textObj.material.opacity = 1;

            } else if (isNeighbor) {
                // 4. 主群集鄰近節點：維持正常大小、字體適中
                node.__solidObj.scale.set(1.0, 1.0, 1.0);
                node.__textObj.textHeight = 3 * s;
                node.__textObj.position.y = 9 * s;
                node.__textObj.color = '#e2e8f0';
                node.__textObj.backgroundColor = 'rgba(15, 23, 42, 0.6)';
                node.__textObj.material.opacity = 0.85;

            } else {
                // 5. 無關背景節點：文字淡化
                node.__textObj.textHeight = 1.2 * s;
                node.__textObj.position.y = 7 * s;
                node.__textObj.color = 'rgba(150, 150, 150, 0.2)';
                node.__textObj.backgroundColor = 'transparent';
                node.__textObj.material.opacity = 0.3;
            }
        });

        // 連線分級：主群集內連線亮青加粗；次要群集連線淡青；背景連線極暗
        myGraph.linkColor(link => {
            if (!isFiltering) return 'rgba(100, 200, 255, 0.5)';
            if (!highlightLinkIds.has(link)) return 'rgba(50, 50, 50, 0.05)';

            const { source, target } = resolveLinkEndpoint(link);
            if (primaryClusterNodeIds.has(source) && primaryClusterNodeIds.has(target)) {
                return 'rgba(0, 240, 255, 0.9)';
            }
            return 'rgba(120, 180, 255, 0.3)';
        });

        myGraph.linkWidth(link => {
            if (!isFiltering) return 1.0;
            if (!highlightLinkIds.has(link)) return 0.1;

            const { source, target } = resolveLinkEndpoint(link);
            if (primaryClusterNodeIds.has(source) && primaryClusterNodeIds.has(target)) {
                return 2.5;
            }
            return 1.0;
        });
    },

    /**
     * 相機自動旋轉邏輯（以原點為焦點繞行；小圖依佈局大小決定半徑，至少 300，大圖固定 300）
     */
    startAutoRotation() {
        let angle = 0;
        let lastTs = null;

        // 以 rAF 與幀間隔 delta 累加角度（約 25 秒/圈），旋轉速度與幀率無關。
        const frame = (ts) => {
            if (myGraph && isAutoRotating) {
                if (lastTs === null) {
                    lastTs = ts;
                } else {
                    angle += ((ts - lastTs) / 1000) * ((Math.PI * 2) / 25);
                    lastTs = ts;
                }
                if (orbitRadius === null) {
                    const { nodes } = myGraph.graphData();
                    if (nodes.some(node => Number.isFinite(node.x))) {
                        const fit = nodes.length <= COMPACT_GRAPH_MAX_NODES
                            ? fitDistance(nodes, { x: 0, y: 0, z: 0 }, 1.1) : 0;
                        orbitRadius = Math.max(DEFAULT_ORBIT_RADIUS, fit);
                    }
                }
                const radius = orbitRadius ?? DEFAULT_ORBIT_RADIUS;
                // duration=0：立即定位，避免預設 1000ms tween 每幀被覆蓋而卡頓
                myGraph.cameraPosition(
                    { x: radius * Math.sin(angle), y: 0, z: radius * Math.cos(angle) },
                    { x: 0, y: 0, z: 0 },
                    0
                );
            } else {
                lastTs = null;
            }
            requestAnimationFrame(frame);
        };
        requestAnimationFrame(frame);
    },

    /**
     * 共用高亮核心：依問題與答案中的實體名比對節點，計算 1-hop 鄰居與連線，並更新視覺。
     * 命中規則：
     *   1. query / answer 內含節點名稱（AI 檢索路徑主匹配）
     *   2. 節點名稱內含 query（右上角節點名稱搜尋框，維持原行為）
     *   3. query / answer 拆解出的單詞與節點名稱完全相同（容錯標點與括號）
     * 排除過短名稱，避免誤命中。
     * @returns {number} 命中節點數
     */
    computeAndApply(query, answerText) {
        if (!myGraph) return 0;

        highlightNodeIds.clear();
        highlightNeighborNodeIds.clear();
        highlightLinkIds.clear();
        searchCenterCache = { x: 0, y: 0, z: 0, count: 0 };

        const q = (query || '').trim().toLowerCase();
        const a = (answerText || '').toLowerCase();
        const { nodes, links } = myGraph.graphData();
        aliasSubCount = buildAliasSubCount(nodes);

        // 將 query / answer 拆成單詞 token，精準比對（過濾標點、括號）
        const tokens = new Set([
            ...q.split(/[^\p{L}\p{N}]+/u),
            ...a.split(/[^\p{L}\p{N}]+/u)
        ].filter(t => t.length >= 2));

        // 問題單獨的 token（僅供主群集「問題主角」判定）
        const queryTokens = new Set(
            q.split(/[^\p{L}\p{N}]+/u).filter(t => t.length >= 2)
        );

        if (q || a) {
            // 單次節點遍歷：找出主匹配節點（相機中心改由主群集計算）
            nodes.forEach(node => {
                const safeName = (node.name || '').toLowerCase();
                if (!safeName) return;

                let isMatched = false;
                if (safeName.length >= 2) {
                    if ((q && q.includes(safeName)) || (a && a.includes(safeName))) {
                        isMatched = true; // 問題/答案內含節點名稱
                    } else if (q && safeName.includes(q)) {
                        isMatched = true; // 名稱內含關鍵字（右上搜尋框）
                    } else if (tokens.has(safeName)) {
                        isMatched = true; // 與問句/答案中某單詞完全一致
                    } else if (getAliasSubstr(q, safeName) || getAliasSubstr(a, safeName)) {
                        isMatched = true; // 問題/答案含節點名的獨特 ≥3 字元子字串（部分名稱/別名，如「海力士」⊂「SK海力士」）
                    } else if (findAlias(node, q, a)) {
                        isMatched = true; // 問題/答案用的是別名表中的其他寫法（如「谷歌」→ Google）
                    }
                }

                if (isMatched) {
                    highlightNodeIds.add(node.id);
                }
            });

            // 拓撲連線分析：找出直接相連的第一圈鄰居節點與連線
            if (highlightNodeIds.size > 0 && links) {
                links.forEach(link => {
                    const { source: sourceId, target: targetId } = resolveLinkEndpoint(link);

                    const isSourceMatched = highlightNodeIds.has(sourceId);
                    const isTargetMatched = highlightNodeIds.has(targetId);

                    if (isSourceMatched || isTargetMatched) {
                        highlightLinkIds.add(link);

                        // 判斷並存入鄰居節點（不可將已被主命中的節點誤判為鄰居）
                        if (isSourceMatched && !highlightNodeIds.has(targetId)) {
                            highlightNeighborNodeIds.add(targetId);
                        }
                        if (isTargetMatched && !highlightNodeIds.has(sourceId)) {
                            highlightNeighborNodeIds.add(sourceId);
                        }
                    }
                });
            }

            // 群集分級：主群集全亮、次要群集淡化；相機中心取自主群集
            this.computeClusters(q, queryTokens);

            isAutoRotating = highlightNodeIds.size === 0;
        } else {
            primaryClusterNodeIds.clear();
            secondaryClusterNodeIds.clear();
            isAutoRotating = true;
        }

        this.updateVisuals();
        return highlightNodeIds.size;
    },

    /**
     * 將高亮子圖拆成連通分量，區分主群集（問題主角優先）與次要群集，
     * 並以主群集節點位置重建相機聚焦中心。
     * 計分 [queryBoost, 命中數, 全域度數]。
     * queryBoost（問題主角）：節點名與問題的吻合度——
     *   1. 節點名完全等於 query
     *   2. 節點名是問題中的獨立單詞（完整名稱出現在問題中）
     *   3. query 是節點名的子字串（query 指的就是此節點，如「海力士」→「SK海力士」）
     * 刻意排除「query 內含節點名」的短名子字串誤判（如「海力士」誤含「力士」）。
     */
    computeClusters(queryLower, queryTokens) {
        primaryClusterNodeIds.clear();
        secondaryClusterNodeIds.clear();

        const { nodes, links } = myGraph.graphData();
        if (highlightNodeIds.size === 0) return;

        // 節點 ID ↔ 名稱對照（供 queryBoost 判定）
        const idToName = {};
        const nodePos = {};
        nodes.forEach(node => {
            const name = (node.name || '').toLowerCase();
            // 問題用別名稱呼此節點時，以該別名計分，否則問題主角會拿不到分數
            idToName[node.id] = queryLower.includes(name) ? name : (findAlias(node, queryLower, '') || name);
            if (node.x !== undefined && !isNaN(node.x)) {
                nodePos[node.id] = { x: node.x, y: node.y, z: node.z };
            }
        });

        // 全域度數（反映節點在整個圖譜的連接強度）
        const globalDeg = {};
        links.forEach(link => {
            const { source, target } = resolveLinkEndpoint(link);
            globalDeg[source] = (globalDeg[source] || 0) + 1;
            globalDeg[target] = (globalDeg[target] || 0) + 1;
        });

        // 高亮子圖鄰接表（僅用被高亮的連線）
        const adj = new Map();
        const addEdge = (a, b) => {
            if (!adj.has(a)) adj.set(a, new Set());
            adj.get(a).add(b);
        };
        highlightLinkIds.forEach(link => {
            const { source, target } = resolveLinkEndpoint(link);
            addEdge(source, target);
            addEdge(target, source);
        });

        // 高亮子圖的所有節點
        const subNodes = new Set([...highlightNodeIds, ...highlightNeighborNodeIds]);

        // BFS 拆連通分量
        const visited = new Set();
        const components = [];
        for (const nodeId of subNodes) {
            if (visited.has(nodeId)) continue;
            const comp = new Set();
            const stack = [nodeId];
            visited.add(nodeId);
            while (stack.length) {
                const cur = stack.pop();
                comp.add(cur);
                (adj.get(cur) || []).forEach(nb => {
                    if (!visited.has(nb) && subNodes.has(nb)) {
                        visited.add(nb);
                        stack.push(nb);
                    }
                });
            }
            components.push(comp);
        }

        // 問題主角計分（queryBoost）：僅看問題文字；完整名稱以長度加權，避免短名巧合勝出
        const boostById = {};
        nodes.forEach(node => {
            const id = node.id;
            if (!highlightNodeIds.has(id)) return;
            const name = idToName[id];
            if (!name || !queryLower) return;
            let b = 0;
            if (queryLower === name) {
                b += 100; // 完全相等
            } else if (queryTokens && queryTokens.has(name)) {
                b += 50; // 完整名稱是問題中的獨立單詞
            }
            if (queryLower.includes(name)) {
                b += name.length * 10; // 問題全文提及完整名稱（較長名稱權重較高）
            }
            if (name.includes(queryLower)) {
                b += 20; // 名稱包含關鍵字（右上搜尋框）
            }
            if (getAliasSubstr(queryLower, name)) {
                b += 5; // 問題含節點名的獨特 ≥3 字元子字串（別名/部分名，如「海力士」⊂「SK海力士」）
            }
            boostById[id] = b;
        });

        // 巢狀短名壓制：若較短名稱是另一已命中較長名稱的子字串，壓低其分數
        // （例：「力士」⊂「SK海力士」，問題同時提到兩者時「SK海力士」才是主角）
        // 壓制值下限設為 0，避免泛用短名（三星、記憶體、DRAM…）被連鎖壓到負分、
        // 而把整個群集的相加分拖垮（真實答案常提到大量實體）。
        const matchedIds = Object.keys(boostById);
        matchedIds.forEach(shortId => {
            const shortName = idToName[shortId];
            matchedIds.forEach(longId => {
                if (longId === shortId) return;
                const longName = idToName[longId];
                if (longName.length > shortName.length && longName.includes(shortName)) {
                    boostById[shortId] = Math.max(0, Math.min(boostById[shortId], (boostById[longId] || 0) - 1));
                }
            });
        });

        // 依計分挑選主群集：boost 取「成員最大 queryBoost」（問題主角），
        // 而非相加——真實答案常提到大量實體，相加會讓多個弱命中節點淹沒真正主角。
        let best = null;
        let bestScore = null;
        components.forEach(comp => {
            let boost = 0;
            let matchedCount = 0;
            let degreeSum = 0;
            comp.forEach(nodeId => {
                if (highlightNodeIds.has(nodeId)) {
                    matchedCount++;
                    boost = Math.max(boost, boostById[nodeId] || 0);
                }
                degreeSum += globalDeg[nodeId] || 0;
            });
            const score = [boost, matchedCount, degreeSum];
            if (!bestScore ||
                score[0] > bestScore[0] ||
                (score[0] === bestScore[0] && score[1] > bestScore[1]) ||
                (score[0] === bestScore[0] && score[1] === bestScore[1] && score[2] > bestScore[2])) {
                best = comp;
                bestScore = score;
            }
        });

        // 填充分級集合
        primaryClusterNodeIds = best;
        components.forEach(comp => {
            if (comp !== best) {
                comp.forEach(nodeId => secondaryClusterNodeIds.add(nodeId));
            }
        });

        // 以主群集節點位置重建相機聚焦中心
        searchCenterCache = { x: 0, y: 0, z: 0, count: 0 };
        primaryClusterNodeIds.forEach(nodeId => {
            const pos = nodePos[nodeId];
            if (pos) {
                searchCenterCache.x += pos.x;
                searchCenterCache.y += pos.y;
                searchCenterCache.z += pos.z;
                searchCenterCache.count++;
            }
        });
    },

    /**
     * 圖譜搜尋節點 (按 Enter 執行)。
     * 核心視圖下 0 命中時自動切換至全圖再比對，避免漏掉非核心節點。
     */
    async searchNodes(keyword) {
        let count = this.computeAndApply(keyword, '');
        if (count === 0 && currentMode === 'core') {
            await this.refresh('full');
            count = this.computeAndApply(keyword, '');
        }
        if (revealIsolatedMatches(keyword, '') > 0) {
            await waitForNodeObjects();
            count = this.computeAndApply(keyword, '');
        }
        return count;
    },

    /**
     * 將相機拉近聚焦於高亮節點 (極速 O(1))
     */
    focusOnHighlightedNodes() {
        if (!myGraph || searchCenterCache.count === 0) return;

        const { x, y, z, count } = searchCenterCache;
        const cx = x / count;
        const cy = y / count;
        const cz = z / count;

        // 依主群集實際佔位決定距離；用「命中數」估算會在命中多時退得太遠
        const cluster = myGraph.graphData().nodes.filter(node => primaryClusterNodeIds.has(node.id));
        const distance = Math.max(160, fitDistance(cluster, { x: cx, y: cy, z: cz }));

        const dir = cluster.length <= COMPACT_GRAPH_MAX_NODES
            ? leastOverlapDirection(cluster, { x: cx, y: cy, z: cz }, distance)
            : { x: 0, y: 0, z: 1 };

        myGraph.cameraPosition(
            { x: cx + distance * dir.x, y: cy + distance * dir.y, z: cz + distance * dir.z },
            { x: cx, y: cy, z: cz },
            2000
        );
    },

    /**
     * AI 檢索高亮聯動 (同步支援 1-Hop 鄰近關聯)。
     * 核心視圖下 0 命中時自動切換至全圖再比對。
     * @returns {number} 命中節點數
     */
    async highlightFromAIResponse(cleanAnswer, searchQuery) {
        if (!myGraph) return 0;

        let count = this.computeAndApply(searchQuery, cleanAnswer);
        if (count === 0 && currentMode === 'core') {
            await this.refresh('full');
            count = this.computeAndApply(searchQuery, cleanAnswer);
        }
        if (revealIsolatedMatches(searchQuery, cleanAnswer) > 0) {
            await waitForNodeObjects();
            count = this.computeAndApply(searchQuery, cleanAnswer);
        }
        if (count > 0) {
            isAutoRotating = false;
            this.focusOnHighlightedNodes();
        }
        return count;
    },

    resize(targetWidth) {
        if (myGraph) {
            myGraph.width(window.innerWidth - targetWidth).height(window.innerHeight);
        }
    }
};
