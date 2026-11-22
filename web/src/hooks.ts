import { useCallback, useState, useSyncExternalStore } from 'react';

/** State kept in localStorage under `key`; a stored value `valid` rejects is ignored. */
export function useStoredState<T extends string>(key: string, initial: T,
                                                 valid: (v: string) => boolean): [T, (v: T) => void] {
  const [value, setValue] = useState<T>(() => {
    try {
      const saved = window.localStorage.getItem(key);
      if (saved != null && valid(saved)) return saved as T;
    } catch {
      // storage refused
    }
    return initial;
  });
  const set = useCallback((v: T) => {
    setValue(v);
    try { window.localStorage.setItem(key, v); } catch { /* not kept */ }
  }, [key]);
  return [value, set];
}

export function useMediaQuery(query: string): boolean {
  return useSyncExternalStore(
    (onChange) => {
      const mq = window.matchMedia(query);
      mq.addEventListener('change', onChange);
      return () => mq.removeEventListener('change', onChange);
    },
    () => window.matchMedia(query).matches,
  );
}

export const SMALL_SCREEN = '(max-width: 700px)';
export const TOUCH = '(pointer: coarse)';
