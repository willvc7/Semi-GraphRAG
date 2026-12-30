/**
 * 知識實體管理 View：實體清單、搜尋過濾、編輯抽屜、刪除、合併。
 * 由原 entity-manager.js 重構：不再處理 tab 切換（交由 tab-registry），
 * 改用 core/api-client，並在實體異動後 emit ENTITIES_CHANGED 供圖譜自動刷新。
 */
import { api } from '../core/api-client.js';
import { EventBus, EVENTS } from '../core/event-bus.js';
import { escapeHtml } from '../core/ui-utils.js';

export function initEntitiesView(tabRegistry) {
    // ==========================================
    // 1. DOM 節點選取
    // ==========================================
    const entitySearchInput = document.getElementById('entity-search-input');
    const entityListContainer = document.getElementById('entity-list-container');
    const openMergeBtn = document.getElementById('open-merge-btn');

    // 實體編輯抽屜 (Drawer)
    const editDrawer = document.getElementById('entity-edit-drawer');
    const closeEditDrawerBtn = document.getElementById('close-edit-drawer-btn');
    const editForm = document.getElementById('entity-edit-form');
    const editNameInput = document.getElementById('edit-entity-name');
    const editTypeInput = document.getElementById('edit-entity-type');
    const editDescTextarea = document.getElementById('edit-entity-desc');
    const saveEntityBtn = document.getElementById('save-entity-btn');
    const deleteEntityBtn = document.getElementById('delete-entity-btn');

    // 實體合併視窗 (Modal)
    const mergeModal = document.getElementById('entity-merge-modal');
    const mergeBackdrop = document.getElementById('merge-modal-backdrop');
    const closeMergeBtn = document.getElementById('close-merge-modal-btn');
    const closeMergeBtnAlt = document.getElementById('close-merge-modal-btn-alt');
    const mergeForm = document.getElementById('entity-merge-form');
    const sourceSelect = document.getElementById('merge-source-select');
    const targetSelect = document.getElementById('merge-target-select');
    const confirmMergeBtn = document.getElementById('confirm-merge-btn');

    // 全域變數快取
    let allEntities = [];
    let originalEntityName = "";

    // ==========================================
    // 3. 向後端拉取實體資料 (GET /api/v1/entities)
    // ==========================================

    async function fetchEntities() {
        entityListContainer.innerHTML = `
            <div class="text-center text-xs text-tech-cyan/50 py-10 animate-pulse">
                正在讀取半導體供應鏈圖譜...
            </div>
        `;

        try {
            const response = await api.listEntities();
            if (response && response.status === 'success') {
                allEntities = response.data;
                renderEntities(allEntities);
                populateMergeSelects(allEntities);
            } else {
                entityListContainer.innerHTML = `
                    <div class="text-center text-xs text-red-400 py-10">
                        後端回應格式錯誤
                    </div>
                `;
            }
        } catch (error) {
            console.error('Failed to list entities:', error);
            const errMsg = error.userMessage || error.message;
            entityListContainer.innerHTML = `
                <div class="text-center text-xs text-red-500 py-10 px-4">
                    連線失敗: ${escapeHtml(errMsg)}
                </div>
            `;
        }
    }

    // ==========================================
    // 4. 動態渲染卡片列表 (科技感 UI)
    // ==========================================

    function renderEntities(list) {
        if (!list || list.length === 0) {
            entityListContainer.innerHTML = `
                <div class="text-center text-xs text-gray-500 py-12">
                    無相符的知識實體。
                </div>
            `;
            return;
        }

        entityListContainer.innerHTML = '';
        list.forEach(ent => {
            const card = document.createElement('div');
            // 套用自訂配色與毛玻璃效果
            card.className = "group bg-black/40 border border-gray-800/80 p-4 rounded hover:border-tech-cyan/60 hover:bg-black/60 transition-all duration-200 cursor-pointer flex flex-col justify-between";

            card.innerHTML = `
                <div>
                    <div class="flex justify-between items-center">
                        <span class="text-[9px] font-semibold bg-tech-purple/20 text-tech-cyan border border-tech-purple/40 px-2 py-0.5 rounded tracking-wider">
                            ${escapeHtml(ent.type)}
                        </span>
                    </div>
                    <h4 class="text-xs font-bold text-slate-100 mt-2.5 group-hover:text-tech-cyan transition-colors duration-150">
                        ${escapeHtml(ent.name)}
                    </h4>
                    <p class="text-[11px] text-gray-400 mt-1.5 line-clamp-3 leading-relaxed">
                        ${escapeHtml(ent.description || '無描述資料')}
                    </p>
                </div>
                <div class="mt-3 pt-2.5 border-t border-gray-900/50 flex justify-between items-center text-[10px] text-gray-500">
                    <span>來源: ${escapeHtml(ent.file_path)}</span>
                    <span class="text-tech-cyan/60 group-hover:text-tech-cyan transition-colors">編輯 &rarr;</span>
                </div>
            `;

            // 綁定點擊，展開 Drawer 並帶入數據
            card.addEventListener('click', () => openEditDrawer(ent));
            entityListContainer.appendChild(card);
        });
    }

    // ==========================================
    // 5. 實體搜尋過濾
    // ==========================================

    entitySearchInput.addEventListener('input', (e) => {
        const query = e.target.value.toLowerCase().trim();
        const filtered = allEntities.filter(ent =>
            ent.name.toLowerCase().includes(query) ||
            (ent.aliases || []).some(alias => alias.toLowerCase().includes(query)) ||
            (ent.description && ent.description.toLowerCase().includes(query)) ||
            ent.type.toLowerCase().includes(query)
        );
        renderEntities(filtered);
    });

    // ==========================================
    // 6. 編輯與重新命名 (POST /api/v1/entities/edit)
    // ==========================================

    // 與 src/indexer/schema.py 的 ENTITY_TYPES 一致；後端會再驗證一次，這裡只是避免自由輸入打出 schema 外的類型
    const SCHEMA_ENTITY_TYPES = ['company', 'technology', 'product', 'event', 'location'];

    function fillTypeOptions(currentType) {
        editTypeInput.innerHTML = '';
        const types = [...SCHEMA_ENTITY_TYPES];
        // UNKNOWN 或舊版類型：保留為選項，只改描述時可以原樣送回（後端允許「維持原類型」）
        const legacy = currentType && !types.includes(currentType.toLowerCase()) ? currentType : null;
        if (legacy) types.unshift(legacy);
        types.forEach(t => {
            const option = document.createElement('option');
            option.value = t;
            option.textContent = t === legacy ? `${t}（目前類型，不在 schema 內）` : t;
            editTypeInput.appendChild(option);
        });
        editTypeInput.value = legacy || (currentType || '').toLowerCase() || SCHEMA_ENTITY_TYPES[0];
    }

    function openEditDrawer(ent) {
        originalEntityName = ent.name;

        editNameInput.value = ent.name;
        fillTypeOptions(ent.type);
        editDescTextarea.value = ent.description || '';

        editDrawer.classList.remove('-translate-x-full');
    }

    function closeDrawer() {
        editDrawer.classList.add('-translate-x-full');
    }

    closeEditDrawerBtn.addEventListener('click', closeDrawer);

    editForm.addEventListener('submit', async (e) => {
        e.preventDefault();

        const currentName = editNameInput.value.trim();
        const type = editTypeInput.value.trim();
        const desc = editDescTextarea.value.trim();

        if (!currentName || !desc) {
            alert('實體名稱與描述內容不可為空！');
            return;
        }

        saveEntityBtn.disabled = true;
        saveEntityBtn.innerText = '後台向量神經鏈計算中...';

        // 判斷名稱是否被修改以驅動重新命名流程
        const isRename = (currentName !== originalEntityName);

        const updatedData = {
            entity_type: type,
            description: desc
        };

        // 如果名稱有變動，代入新名稱，後端 aedit_entity 的 allow_rename 會執行重新導向
        if (isRename) {
            updatedData["entity_name"] = currentName;
        }

        try {
            const response = await api.editEntity({
                entity_name: originalEntityName, // 舊名稱
                updated_data: updatedData,       // 更新包
                allow_rename: isRename,          // 開啟/關閉重新命名
                allow_merge: false
            });

            if (response && response.status === 'success') {
                alert(isRename ? '重新命名成功！所有關係線已自動重定向。' : '實體屬性更新成功！');
                closeDrawer();
                fetchEntities(); // 刷新清單
                EventBus.emit(EVENTS.ENTITIES_CHANGED);
            } else {
                alert('系統回應異常，請檢查日誌');
            }
        } catch (error) {
            console.error('Failed to edit entity:', error);
            const detail = error.userMessage || error.message;
            alert(`儲存失敗: ${detail}`);
        } finally {
            saveEntityBtn.disabled = false;
            saveEntityBtn.innerText = '更新實體';
        }
    });

    // ==========================================
    // 7. 刪除實體 (DELETE /api/v1/entities/{name})
    // ==========================================

    deleteEntityBtn.addEventListener('click', async () => {
        if (!originalEntityName) return;

        const confirmCheck = confirm(
            `⚠️ 警告：您即將執行【刪除實體】操作！\n\n` +
            `實體名稱: 「${originalEntityName}」\n\n` +
            `此破壞性操作將執行：\n` +
            `1. 圖譜中刪除此節點\n` +
            `2. 自動切斷並刪除與其關聯的所有關係線 (Edges)\n` +
            `3. 永久清除其對應的向量索引\n\n` +
            `是否確定執行？`
        );

        if (!confirmCheck) return;

        deleteEntityBtn.disabled = true;
        deleteEntityBtn.innerText = '清除資料庫資源中...';

        try {
            const response = await api.deleteEntity(originalEntityName);

            if (response && response.status === 'success') {
                alert(`實體「${originalEntityName}」已刪除。`);
                closeDrawer();
                fetchEntities();
                EventBus.emit(EVENTS.ENTITIES_CHANGED);
            } else {
                alert('刪除操作失敗');
            }
        } catch (error) {
            console.error('Failed to delete entity:', error);
            const detail = error.userMessage || error.message;
            alert(`刪除失敗: ${detail}`);
        } finally {
            deleteEntityBtn.disabled = false;
            deleteEntityBtn.innerText = '刪除實體';
        }
    });

    // ==========================================
    // 8. 實體合併引擎邏輯 (POST /api/v1/entities/merge)
    // ==========================================

    function populateMergeSelects(list) {
        // 清空現有選項，並建立預設值
        sourceSelect.innerHTML = '<option value="">請選擇...</option>';
        targetSelect.innerHTML = '<option value="">請選擇...</option>';

        // 依實體遞迴填充下拉選單
        list.forEach(ent => {
            const option = document.createElement('option');
            option.value = ent.name;
            option.textContent = `${ent.name} (${ent.type})`;

            sourceSelect.appendChild(option);
            targetSelect.appendChild(option.cloneNode(true));
        });
    }

    openMergeBtn.addEventListener('click', () => {
        mergeModal.classList.remove('hidden');
        mergeModal.classList.add('flex');
    });

    function closeMergeModal() {
        mergeModal.classList.add('hidden');
        mergeModal.classList.remove('flex');
        sourceSelect.value = '';
        targetSelect.value = '';
    }

    // 關閉 Modal 的三個事件點
    closeMergeBtn.addEventListener('click', closeMergeModal);
    closeMergeBtnAlt.addEventListener('click', closeMergeModal);
    mergeBackdrop.addEventListener('click', closeMergeModal);

    mergeForm.addEventListener('submit', async (e) => {
        e.preventDefault();

        const source = sourceSelect.value;
        const target = targetSelect.value;

        if (!source || !target) {
            alert('請完整選擇要合併的兩個實體！');
            return;
        }

        if (source === target) {
            alert('無法將相同實體進行自我合併。');
            return;
        }

        confirmMergeBtn.disabled = true;
        confirmMergeBtn.innerText = '重塑拓撲圖與計算向量中...';

        try {
            const response = await api.mergeEntities({
                source_entities: [source],
                target_entity: target
            });

            if (response && response.status === 'success') {
                alert(`合併成功！已將「${source}」的所有邊關係線重定向合併至「${target}」！`);
                closeMergeModal();
                fetchEntities();
                EventBus.emit(EVENTS.ENTITIES_CHANGED);
            } else {
                alert('合併失敗，請至後端終端機檢視錯誤');
            }
        } catch (error) {
            console.error('Failed to merge entities:', error);
            const detail = error.userMessage || error.message;
            alert(`合併操作失敗: ${detail}`);
        } finally {
            confirmMergeBtn.disabled = false;
            confirmMergeBtn.innerText = '確認合併';
        }
    });

    // 切換至本 tab 時重新拉取最新實體
    tabRegistry.register('entities', fetchEntities);
}
