import { useContext } from 'react';
import { ToastContext } from '../lib/toast-context';

/** Access the global toast dispatcher; no-op outside a ToastProvider. */
export function useShowToast() {
  return useContext(ToastContext);
}