/**
 * CSV 上傳元件：檔案選擇 / 拖曳上傳 → 提交至後端排入背景 job → 通知 job monitor。
 */
import { api } from '../core/api-client.js';
import { EventBus, EVENTS } from '../core/event-bus.js';
import { escapeHtml, toast } from '../core/ui-utils.js';

export function initUploadZone({ onJobStarted }) {
    const dropZone = document.getElementById('upload-drop-zone');
    const fileInput = document.getElementById('csv-file-input');
    const fileNameEl = document.getElementById('csv-file-name');
    const uploadBtn = document.getElementById('upload-btn');
    const resultEl = document.getElementById('upload-result');

    let selectedFile = null;

    function selectFile(file) {
        if (!file) return;
        if (!file.name.toLowerCase().endsWith('.csv')) {
            toast('僅接受 .csv 檔案', 'error');
            return;
        }
        selectedFile = file;
        fileNameEl.textContent = file.name;
        dropZone.classList.add('border-tech-cyan');
    }

    dropZone.addEventListener('click', () => fileInput.click());
    fileInput.addEventListener('change', (e) => selectFile(e.target.files[0]));

    dropZone.addEventListener('dragover', (e) => {
        e.preventDefault();
        dropZone.classList.add('border-tech-cyan');
    });
    dropZone.addEventListener('dragleave', () => dropZone.classList.remove('border-tech-cyan'));
    dropZone.addEventListener('drop', (e) => {
        e.preventDefault();
        dropZone.classList.remove('border-tech-cyan');
        selectFile(e.dataTransfer.files[0]);
    });

    // ==========================================
    // 上傳並排入背景擷取 (POST /api/v1/ingest/upload)
    // ==========================================
    uploadBtn.addEventListener('click', async () => {
        if (!selectedFile) {
            toast('請先選擇 CSV 檔案', 'error');
            return;
        }

        const formData = new FormData();
        formData.append('file', selectedFile);

        uploadBtn.disabled = true;
        uploadBtn.innerText = '上傳中...';
        resultEl.classList.add('hidden');

        try {
            const data = await api.uploadCsv(formData);
            resultEl.innerHTML = `
                <div class="p-3 bg-emerald-900/20 border border-emerald-500/40 rounded text-xs text-emerald-300">
                    ✅ ${escapeHtml(data.message || 'CSV 已上傳，擷取已排入背景執行。')}
                </div>
            `;
            resultEl.classList.remove('hidden');
            if (data.job_id) {
                EventBus.emit(EVENTS.INGEST_STARTED, data.job_id);
                if (typeof onJobStarted === 'function') onJobStarted(data.job_id);
            }
        } catch (error) {
            const detail = error.userMessage || error.message;
            resultEl.innerHTML = `
                <div class="p-3 bg-red-900/30 border border-red-500/40 rounded text-xs text-red-300">
                    ❌ 上傳失敗: ${escapeHtml(detail)}
                </div>
            `;
            resultEl.classList.remove('hidden');
        } finally {
            uploadBtn.disabled = false;
            uploadBtn.innerText = '上傳 CSV 並擷取';
        }
    });
}
