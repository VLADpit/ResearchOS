import { useEffect, useState } from 'react';

/**
 * Return `value` after it stops changing for `delayMs`.
 * Used to debounce free-text search inputs so each keystroke does not
 * trigger a server request.
 */
export function useDebouncedValue<T>(value: T, delayMs = 300): T {
  const [debounced, setDebounced] = useState(value);

  useEffect(() => {
    const timer = setTimeout(() => setDebounced(value), delayMs);
    return () => clearTimeout(timer);
  }, [value, delayMs]);

  return debounced;
}