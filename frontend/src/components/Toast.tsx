import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from 'react';
import { ToastContext, type ShowToast, type ToastTone } from '../lib/toast-context';

/** Auto-dismiss window for ephemeral confirmations (audit §5.1). */
const TOAST_DURATION_MS = 5000;

/** Keep at most this many toasts stacked at once. */
const MAX_VISIBLE_TOASTS = 4;

interface ToastRecord {
  id: number;
  tone: ToastTone;
  message: string;
}

interface ToastProviderProps {
  children: ReactNode;
}

/**
 * Global toast host (Task 07.6.1): renders ephemeral success/error notices
 * in a fixed live region. Toasts must only reflect operations the backend
 * confirmed — no simulated successes.
 */
export function ToastProvider({ children }: ToastProviderProps) {
  const [toasts, setToasts] = useState<ToastRecord[]>([]);
  const nextIdRef = useRef(1);
  const timersRef = useRef(new Map<number, number>());

  const dismiss = useCallback((id: number) => {
    const timer = timersRef.current.get(id);
    if (timer !== undefined) {
      window.clearTimeout(timer);
      timersRef.current.delete(id);
    }
    setToasts((current) => current.filter((toast) => toast.id !== id));
  }, []);

  const show = useCallback<ShowToast>((message, tone = 'info') => {
    const id = nextIdRef.current++;
    setToasts((current) => [...current.slice(-(MAX_VISIBLE_TOASTS - 1)), { id, tone, message }]);
    const timer = window.setTimeout(() => dismiss(id), TOAST_DURATION_MS);
    timersRef.current.set(id, timer);
  }, [dismiss]);

  // Never leak timers when the provider unmounts.
  useEffect(() => {
    const timers = timersRef.current;
    return () => {
      timers.forEach((timer) => window.clearTimeout(timer));
      timers.clear();
    };
  }, []);

  const contextValue = useMemo(() => show, [show]);

  return (
    <ToastContext.Provider value={contextValue}>
      {children}
      <div className="toast-container" aria-live="polite">
        {toasts.map((toast) => (
          <div
            key={toast.id}
            className={`toast toast--${toast.tone}`}
            role={toast.tone === 'error' ? 'alert' : 'status'}
          >
            <p className="toast__message">{toast.message}</p>
            <button
              type="button"
              className="toast__close"
              aria-label="Закрыть уведомление"
              onClick={() => dismiss(toast.id)}
            >
              ✕
            </button>
          </div>
        ))}
      </div>
    </ToastContext.Provider>
  );
}