/**
 * UI 共用工具：toast、HTML 跳脫、時間格式化、DOM 建立輔助
 */

/**
 * 輕量 toast 通知（需要 index.html 內有 #toast-container）
 */
export function toast(message, type = 'info', duration = 4000) {
    const container = document.getElementById('toast-container');
    if (!container) {
        console.warn('[toast] #toast-container 不存在，略過:', message);
        return;
    }
    const colorMap = {
        success: 'border-emerald-500/60 text-emerald-300',
        error: 'border-red-500/60 text-red-300',
        info: 'border-tech-cyan/60 text-tech-cyan',
    };
    const el = document.createElement('div');
    el.className = `bg-black/80 border ${colorMap[type] || colorMap.info} rounded px-3 py-2 text-xs shadow-lg backdrop-blur-md transition-all duration-300`;
    el.textContent = message;
    container.appendChild(el);

    setTimeout(() => {
        el.style.opacity = '0';
        el.style.transform = 'translateY(-4px)';
        setTimeout(() => el.remove(), 300);
    }, duration);
}

export function escapeHtml(value) {
    return String(value ?? '')
        .replace(/&/g, '&amp;')
        .replace(/</g, '&lt;')
        .replace(/>/g, '&gt;')
        .replace(/"/g, '&quot;')
        .replace(/'/g, '&#39;');
}

/**
 * 只放行 http/https 網址；javascript:、data: 等其他協定一律回傳 '#'。
 * 回傳值仍需經 escapeHtml 才能放進 HTML 屬性。
 */
export function safeUrl(value) {
    try {
        const url = new URL(String(value ?? ''), window.location.href);
        return (url.protocol === 'http:' || url.protocol === 'https:') ? url.href : '#';
    } catch {
        return '#';
    }
}

export function formatTime(timestamp) {
    if (!timestamp) return '—';
    const d = new Date(timestamp * 1000);
    return d.toLocaleString('zh-TW', { hour12: false });
}

export function createElement(tag, className, text) {
    const el = document.createElement(tag);
    if (className) el.className = className;
    if (text !== undefined) el.textContent = text;
    return el;
}
