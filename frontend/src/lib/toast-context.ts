import { createContext } from 'react';

/** Visual tone of a toast; only `error` uses the assertive live region. */
export type ToastTone = 'info' | 'success' | 'error';

/** Function exposed to the whole tree for showing ephemeral confirmations. */
export type ShowToast = (message: string, tone?: ToastTone) => void;

const noopShowToast: ShowToast = () => {};

/**
 * Toast context with a no-op default so components can request a toast even
 * when no `ToastProvider` is mounted (tests, isolated renders).
 */
export const ToastContext = createContext<ShowToast>(noopShowToast);