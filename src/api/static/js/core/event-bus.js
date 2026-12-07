/**
 * 輕量全域事件匯流排：模組間溝通一律透過事件，避免直接耦合 DOM/互相呼叫。
 */
const listeners = new Map();

export const EVENTS = {
    INGEST_STARTED: 'INGEST_STARTED',
    INGEST_COMPLETED: 'INGEST_COMPLETED',
    ENTITIES_CHANGED: 'ENTITIES_CHANGED',
};

export const EventBus = {
    on(event, fn) {
        if (!listeners.has(event)) listeners.set(event, new Set());
        listeners.get(event).add(fn);
    },
    off(event, fn) {
        listeners.get(event)?.delete(fn);
    },
    emit(event, payload) {
        (listeners.get(event) || []).forEach(fn => {
            try {
                fn(payload);
            } catch (e) {
                console.error(`[EventBus] handler error on "${event}"`, e);
            }
        });
    },
};
