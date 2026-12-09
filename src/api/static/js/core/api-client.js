/**
 * 單一 API 通訊層：
 * - 統一使用相對路徑（不再寫死 localhost）
 * - 統一錯誤處理：非 2xx 時將 detail/message 寫入 err.userMessage
 * - 集中所有後端端點，view/component 不得直接呼叫 axios
 */
import { API_BASE } from '../config.js';

const instance = axios.create({
    baseURL: API_BASE,
    timeout: 120000,
});

// 管理權杖：後端設定 ADMIN_API_TOKEN 時，修改類端點需要 X-Admin-Token。
// 存在 sessionStorage（關閉分頁即清除），不寫進程式或網址。
const ADMIN_TOKEN_KEY = 'semiGraphragAdminToken';

instance.interceptors.request.use(config => {
    const token = sessionStorage.getItem(ADMIN_TOKEN_KEY);
    if (token) {
        config.headers = config.headers || {};
        config.headers['X-Admin-Token'] = token;
    }
    return config;
});

instance.interceptors.response.use(
    res => res,
    async err => {
        const config = err.config;
        // 401 = 權杖缺少或錯誤：詢問一次後重送；取消輸入則照常回報錯誤
        if (err.response?.status === 401 && config && !config.__adminRetried) {
            sessionStorage.removeItem(ADMIN_TOKEN_KEY);
            const token = window.prompt('此操作需要管理權杖（ADMIN_API_TOKEN）：');
            if (token) {
                sessionStorage.setItem(ADMIN_TOKEN_KEY, token.trim());
                config.__adminRetried = true;
                return instance.request(config);
            }
        }
        err.userMessage = err.response?.data?.detail || err.message;
        return Promise.reject(err);
    }
);

export const api = {
    // --- 圖譜 ---
    fetchGraph: (mode = 'full') => instance.get('/graph/export', { params: { mode } }).then(r => r.data),

    // --- AI 檢索 ---
    search: payload => instance.post('/search', payload).then(r => r.data),

    // --- 擷取 ---
    triggerIngest: () => instance.post('/ingest/trigger', { source_type: 'manual' }).then(r => r.data),
    getIngestSources: () => instance.get('/ingest/sources').then(r => r.data),
    getJob: jobId => instance.get(`/ingest/jobs/${encodeURIComponent(jobId)}`).then(r => r.data),
    listJobs: () => instance.get('/ingest/jobs').then(r => r.data.jobs || []),
    uploadCsv: formData => instance.post('/ingest/upload', formData, { timeout: 0 }).then(r => r.data),

    // --- 實體管理 ---
    listEntities: () => instance.get('/entities').then(r => r.data),
    editEntity: payload => instance.post('/entities/edit', payload).then(r => r.data),
    deleteEntity: name => instance.delete(`/entities/${encodeURIComponent(name)}`).then(r => r.data),
    mergeEntities: payload => instance.post('/entities/merge', payload).then(r => r.data),

    // --- 管理中心 (Admin) ---
    getAdminConfig: () => instance.get('/admin/config').then(r => r.data),
    updateAdminConfig: payload => instance.put('/admin/config', payload).then(r => r.data),
    reloadOntology: () => instance.post('/admin/ontology/reload').then(r => r.data),
};
