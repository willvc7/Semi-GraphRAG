/**
 * 來源與 Seed 管理 View（管理中心）：
 * - 資料來源（RSS）：以「勾選式」啟用支援的來源目錄（settings.yaml rss_feed_catalog），
 *   不做手填 URL；CSV 請至「資料擷取」分頁上傳。
 * - Seed 實體：檢視（YAML / 自訂 / 資料庫 badge）、新增/移除自訂 seed。
 * - 靜態 Ontology：檢視統計 + 重新載入。
 */
import { api } from '../core/api-client.js';
import { escapeHtml, toast } from '../core/ui-utils.js';

export function initSettingsView(tabRegistry) {
    // ===== DOM =====
    const feedCatalogList = document.getElementById('feed-catalog-list');
    const customRssList = document.getElementById('custom-rss-list');
    const sourcesSaveBtn = document.getElementById('sources-save-btn');
    const sourcesResetBtn = document.getElementById('sources-reset-btn');
    const sourcesBadge = document.getElementById('sources-badge');
    const sourcesOverrideNote = document.getElementById('sources-override-note');

    const seedsList = document.getElementById('seeds-list');
    const seedsCount = document.getElementById('seeds-count');
    const seedAddInput = document.getElementById('seed-add-input');
    const seedAddBtn = document.getElementById('seed-add-btn');

    const ontologyStats = document.getElementById('ontology-stats');
    const ontologyReloadBtn = document.getElementById('ontology-reload-btn');

    // ===== 狀態 =====
    let catalog = [];       // [{name, url, enabled}]
    let customRss = [];
    let extraSeeds = [];
    let seedEffective = [];
    let yamlSeeds = [];
    let dbSeeds = [];
    let sourcesOverridden = false;

    // ===== 渲染 =====
    function renderSources() {
        sourcesBadge.textContent = sourcesOverridden ? '（已覆寫）' : '（YAML 設定）';
        sourcesOverrideNote.classList.toggle('hidden', !sourcesOverridden);
        sourcesOverrideNote.textContent = '目前來源為管理中心覆寫值，僅顯示在此；settings.yaml 未受影響。';

        feedCatalogList.innerHTML = catalog.length
            ? catalog.map((item, i) => `
                <label class="flex items-start gap-2 cursor-pointer group hover:bg-black/20 rounded px-1 py-1 transition-colors">
                    <input type="checkbox" data-catalog-index="${i}" class="mt-0.5 accent-tech-cyan cursor-pointer shrink-0" ${item.enabled ? 'checked' : ''}>
                    <span class="min-w-0">
                        <span class="text-[11px] text-gray-200 block leading-tight">${escapeHtml(item.name)}</span>
                        <span class="text-[9px] text-gray-500 block truncate">${escapeHtml(item.url)}</span>
                    </span>
                </label>`).join('')
            : '<div class="text-[10px] text-gray-600">settings.yaml 未設定 rss_feed_catalog</div>';

        customRssList.innerHTML = customRss.length
            ? customRss.map(url => `
                <div class="flex items-center gap-2 mt-1">
                    <span class="text-[9px] font-semibold bg-amber-900/30 text-amber-300 border border-amber-500/40 px-1.5 py-0.5 rounded shrink-0">自訂</span>
                    <span class="text-[10px] text-gray-400 truncate" title="${escapeHtml(url)}">${escapeHtml(url)}</span>
                </div>`).join('')
            : '';
    }

    function renderSeeds() {
        seedsCount.textContent = `共 ${seedEffective.length} 筆`;
        const extraSet = new Set(extraSeeds);
        const yamlSet = new Set(yamlSeeds);
        const dbSet = new Set(dbSeeds);

        seedsList.innerHTML = seedEffective.map((name, i) => {
            const badge = extraSet.has(name)
                ? '<span class="text-[9px] font-semibold bg-tech-cyan/20 text-tech-cyan border border-tech-cyan/40 px-1.5 py-0.5 rounded shrink-0">自訂</span>'
                : yamlSet.has(name)
                    ? '<span class="text-[9px] font-semibold bg-gray-700/50 text-gray-300 border border-gray-600 px-1.5 py-0.5 rounded shrink-0">YAML</span>'
                    : '<span class="text-[9px] font-semibold bg-emerald-900/30 text-emerald-300 border border-emerald-500/40 px-1.5 py-0.5 rounded shrink-0">資料庫</span>';
            const removeBtn = extraSet.has(name)
                ? `<button data-remove-seed="${i}" class="text-red-400/80 hover:text-red-300 text-[10px] opacity-0 group-hover:opacity-100 transition-opacity shrink-0" title="移除自訂 seed">✕</button>`
                : '';
            return `
                <div class="flex items-center justify-between gap-2 group">
                    <div class="flex items-center gap-2 min-w-0">
                        ${badge}
                        <span class="text-[10px] text-gray-300 truncate">${escapeHtml(name)}</span>
                    </div>
                    ${removeBtn}
                </div>`;
        }).join('');

        if (!seedEffective.length) {
            seedsList.innerHTML = '<div class="text-[10px] text-gray-600">無任何 seed 實體</div>';
        }
    }

    function renderOntology(stats) {
        ontologyStats.innerHTML = `
            <div>公司: <span class="text-tech-cyan font-semibold">${stats.companies || 0}</span></div>
            <div>分類: <span class="text-tech-cyan font-semibold">${stats.categories || 0}</span></div>
            <div>其他節點: <span class="text-gray-500">${stats.other || 0}</span></div>
        `;
    }

    // ===== 讀取 =====
    async function load() {
        try {
            const data = await api.getAdminConfig();
            catalog = data.feed_catalog || [];
            customRss = data.custom_rss_feeds || [];
            sourcesOverridden = Boolean(data.sources_overrides.rss_feeds || data.sources_overrides.csv_files);
            extraSeeds = data.seeds.extra || [];
            seedEffective = data.seeds.effective || [];
            yamlSeeds = data.seeds.yaml || [];
            dbSeeds = data.seeds.db || [];
            renderSources();
            renderSeeds();
            renderOntology(data.ontology_stats || {});
        } catch (error) {
            toast('讀取設定失敗：' + (error.userMessage || error.message), 'error');
        }
    }

    // ===== 勾選的 RSS URL =====
    function checkedUrls() {
        return Array.from(feedCatalogList.querySelectorAll('input[type="checkbox"]:checked'))
            .map(cb => catalog[Number(cb.dataset.catalogIndex)].url);
    }

    // ===== 儲存 / 重設 =====
    sourcesSaveBtn.addEventListener('click', async () => {
        const enabled = checkedUrls();
        sourcesSaveBtn.disabled = true;
        sourcesSaveBtn.innerText = '儲存中...';
        try {
            const res = await api.updateAdminConfig({ enabled_rss_feeds: enabled });
            toast('來源設定已儲存，下次擷取立即生效。', 'success');
            if (res && res.data) {
                catalog = res.data.feed_catalog || [];
                customRss = res.data.custom_rss_feeds || [];
                sourcesOverridden = true;
                renderSources();
            }
        } catch (error) {
            toast('儲存失敗：' + (error.userMessage || error.message), 'error');
        } finally {
            sourcesSaveBtn.disabled = false;
            sourcesSaveBtn.innerText = '儲存來源變更';
        }
    });

    sourcesResetBtn.addEventListener('click', async () => {
        sourcesResetBtn.disabled = true;
        try {
            const res = await api.updateAdminConfig({ reset_sources: true });
            toast('來源已重設回 settings.yaml 設定。', 'success');
            if (res && res.data) {
                catalog = res.data.feed_catalog || [];
                customRss = res.data.custom_rss_feeds || [];
                sourcesOverridden = false;
                renderSources();
            }
        } catch (error) {
            toast('重設失敗：' + (error.userMessage || error.message), 'error');
        } finally {
            sourcesResetBtn.disabled = false;
        }
    });

    // ===== Seed 增刪 =====
    seedAddBtn.addEventListener('click', async () => {
        const name = seedAddInput.value.trim();
        if (!name) { toast('請輸入 seed 實體名稱', 'error'); return; }
        if (seedEffective.includes(name)) { toast('該 seed 已存在', 'error'); return; }
        const next = [...extraSeeds, name];
        try {
            const res = await api.updateAdminConfig({ seed_entities_extra: next });
            extraSeeds = res.data.seeds.extra || [];
            seedEffective = res.data.seeds.effective || [];
            yamlSeeds = res.data.seeds.yaml || [];
            dbSeeds = res.data.seeds.db || [];
            seedAddInput.value = '';
            renderSeeds();
            toast(`已新增 seed「${name}」。`, 'success');
        } catch (error) {
            toast('新增失敗：' + (error.userMessage || error.message), 'error');
        }
    });

    seedsList.addEventListener('click', async (e) => {
        const btn = e.target.closest('[data-remove-seed]');
        if (!btn) return;
        const index = Number(btn.dataset.removeSeed);
        const name = seedEffective[index];
        if (!extraSeeds.includes(name)) return;
        const next = extraSeeds.filter(s => s !== name);
        try {
            const res = await api.updateAdminConfig({ seed_entities_extra: next });
            extraSeeds = res.data.seeds.extra || [];
            seedEffective = res.data.seeds.effective || [];
            yamlSeeds = res.data.seeds.yaml || [];
            dbSeeds = res.data.seeds.db || [];
            renderSeeds();
            toast(`已移除 seed「${name}」。`, 'success');
        } catch (error) {
            toast('移除失敗：' + (error.userMessage || error.message), 'error');
        }
    });

    // ===== Ontology 重載 =====
    ontologyReloadBtn.addEventListener('click', async () => {
        ontologyReloadBtn.disabled = true;
        ontologyReloadBtn.innerText = '重載中...';
        try {
            const res = await api.reloadOntology();
            toast(res.message || 'ontology 已重新載入。', 'success');
            await load();
        } catch (error) {
            toast('重載失敗：' + (error.userMessage || error.message), 'error');
        } finally {
            ontologyReloadBtn.disabled = false;
            ontologyReloadBtn.innerText = '⟳ 重新載入靜態 Ontology';
        }
    });

    // 切換至本 tab 時重新讀取
    tabRegistry.register('settings', load);
}