import { useCallback, useEffect, useRef, useState, useSyncExternalStore } from 'react';

import { isIgnorable } from './api/client';

/** Runs `fn`, with a busy flag and the message of its error (none for a
 *  sign-out or a cancelled request). `run` calls the `fn` of the latest render. */
export function useAction<A extends unknown[]>(fn: (...args: A) => Promise<void>):
    { run: (...args: A) => void; busy: boolean; error: string | null } {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const mounted = useRef(true);
  useEffect(() => {
    mounted.current = true;
    return () => { mounted.current = false; };
  }, []);
  const run = (...args: A) => {
    setBusy(true);
    setError(null);
    void (async () => {
      try {
        await fn(...args);
      } catch (e) {
        if (mounted.current && !isIgnorable(e)) setError((e as Error).message);
      } finally {
        if (mounted.current) setBusy(false);
      }
    })();
  };
  return { run, busy, error };
}

/** State kept in localStorage under `key`, or for the tab alone in
 *  sessionStorage; a stored value `valid` rejects is ignored. */
export function useStoredState<T extends string>(key: string, initial: T, valid: (v: string) => boolean,
                                                 where: 'local' | 'session' = 'local'): [T, (v: T) => void] {
  const storage = () => (where === 'session' ? window.sessionStorage : window.localStorage);
  const [value, setValue] = useState<T>(() => {
    try {
      const saved = storage().getItem(key);
      if (saved != null && valid(saved)) return saved as T;
    } catch {
      // storage refused
    }
    return initial;
  });
  const set = useCallback((v: T) => {
    setValue(v);
    try { storage().setItem(key, v); } catch { /* not kept */ }
  }, [key, where]);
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
