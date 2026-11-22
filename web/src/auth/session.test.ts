import { describe, expect, it } from 'vitest';

import { oidcSettings } from '../config';
import { API_KEY_STORE, ApiKeySession, safeReturnTo } from './session';

class MemoryStorage implements Storage {
  private m = new Map<string, string>();
  get length() { return this.m.size; }
  clear() { this.m.clear(); }
  getItem(k: string) { return this.m.get(k) ?? null; }
  key(i: number) { return [...this.m.keys()][i] ?? null; }
  removeItem(k: string) { this.m.delete(k); }
  setItem(k: string, v: string) { this.m.set(k, v); }
}

describe('safeReturnTo', () => {
  it('only goes back to paths on this site', () => {
    expect(safeReturnTo('/explore?x=1')).toBe('/explore?x=1');
    expect(safeReturnTo('//evil.example/x')).toBe('/explore');
    expect(safeReturnTo('/\\evil.example')).toBe('/explore');
    expect(safeReturnTo('https://evil.example')).toBe('/explore');
    expect(safeReturnTo(undefined)).toBe('/explore');
  });
});

describe('ApiKeySession', () => {
  it('signs in with a saved key, sends it, and forgets it on sign-out', async () => {
    const store = new MemoryStorage();
    store.setItem(API_KEY_STORE, 'rt_saved');
    const s = new ApiKeySession(store);
    expect(s.getState().status).toBe('loading');
    await s.init();
    expect(s.getState().status).toBe('signedIn');
    expect(s.headers()).toEqual({ 'X-API-Key': 'rt_saved' });
    await s.signOut();
    expect(s.getState().status).toBe('signedOut');
    expect(store.getItem(API_KEY_STORE)).toBeNull();
    expect(s.headers()).toEqual({});
  });

  it('expires a refused key, saying why', async () => {
    const store = new MemoryStorage();
    const s = new ApiKeySession(store);
    await s.init();
    expect(s.getState().status).toBe('signedOut');
    let changes = 0;
    s.subscribe(() => { changes++; });
    s.signInWithKey('  rt_new ');
    expect(store.getItem(API_KEY_STORE)).toBe('rt_new');
    expect(await s.renew()).toBe(false);
    s.expire('invalid or revoked API key');
    expect(s.getState()).toEqual({ status: 'signedOut', email: null, message: 'invalid or revoked API key' });
    expect(store.getItem(API_KEY_STORE)).toBeNull();
    expect(changes).toBe(2);
  });
});

describe('oidcSettings', () => {
  it('needs both the issuer and the client id', () => {
    expect(oidcSettings({})).toBeNull();
    expect(oidcSettings({ VITE_AUTH_AUTHORITY: 'https://issuer' })).toBeNull();
    expect(oidcSettings({ VITE_AUTH_AUTHORITY: ' https://issuer ', VITE_AUTH_CLIENT_ID: 'abc',
                          VITE_AUTH_LOGOUT_URL: 'https://x.auth.us-east-1.amazoncognito.com/logout' }))
      .toEqual({ authority: 'https://issuer', clientId: 'abc', scope: 'openid email',
                 logoutUrl: 'https://x.auth.us-east-1.amazoncognito.com/logout' });
  });
});
