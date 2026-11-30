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

/** A set of strings kept in sessionStorage under `key`: for as long as the
 *  tab is open, through a sign-in's round trip, and no longer. */
export function useSessionSet(key: string): [ReadonlySet<string>, (next: ReadonlySet<string>) => void] {
  const [value, setValue] = useState<ReadonlySet<string>>(() => {
    try {
      const saved = JSON.parse(window.sessionStorage.getItem(key) ?? '[]');
      if (Array.isArray(saved)) return new Set(saved.filter((v) => typeof v === 'string'));
    } catch {
      // storage refused, or not ours
    }
    return new Set();
  });
  const set = useCallback((next: ReadonlySet<string>) => {
    setValue(next);
    try { window.sessionStorage.setItem(key, JSON.stringify([...next])); } catch { /* not kept */ }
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
