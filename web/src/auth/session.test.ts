import { afterEach, describe, expect, it, vi } from 'vitest';

import { oidcSettings, type OidcSettings } from '../config';
import { OidcSession, safeReturnTo } from './session';

class MemoryStorage implements Storage {
  private m = new Map<string, string>();
  get length() { return this.m.size; }
  clear() { this.m.clear(); }
  getItem(k: string) { return this.m.get(k) ?? null; }
  key(i: number) { return [...this.m.keys()][i] ?? null; }
  removeItem(k: string) { this.m.delete(k); }
  setItem(k: string, v: string) { this.m.set(k, v); }
}

afterEach(() => { vi.unstubAllGlobals(); });

describe('safeReturnTo', () => {
  it('only goes back to paths on this site', () => {
    expect(safeReturnTo('/explore?x=1')).toBe('/explore?x=1');
    expect(safeReturnTo('//evil.example/x')).toBe('/explore');
    expect(safeReturnTo('/\\evil.example')).toBe('/explore');
    expect(safeReturnTo('https://evil.example')).toBe('/explore');
    expect(safeReturnTo(undefined)).toBe('/explore');
  });
});

describe('oidcSettings', () => {
  it('needs both the issuer and the client id', () => {
    expect(oidcSettings({})).toBeNull();
    expect(oidcSettings({ VITE_AUTH_AUTHORITY: 'https://issuer' })).toBeNull();
    expect(oidcSettings({ VITE_AUTH_AUTHORITY: ' https://issuer ', VITE_AUTH_CLIENT_ID: 'abc',
                          VITE_AUTH_LOGOUT_URL: 'https://x.auth.us-east-1.amazoncognito.com/logout',
                          VITE_AUTH_SIGNUP_URL: 'https://x.auth.us-east-1.amazoncognito.com/signup' }))
      .toEqual({ authority: 'https://issuer', clientId: 'abc', scope: 'openid email',
                 logoutUrl: 'https://x.auth.us-east-1.amazoncognito.com/logout',
                 signupUrl: 'https://x.auth.us-east-1.amazoncognito.com/signup' });
  });
});

// A Cognito-shaped identity provider: discovery, the token endpoint, and the
// managed login pages' /signup and /logout.
const ISSUER = 'https://cognito-idp.us-east-1.amazonaws.com/us-east-1_test';
const AUTH = 'https://rocktalk.auth.us-east-1.amazoncognito.com';
const APP = 'https://rocktalk.example';
const SETTINGS: OidcSettings = {
  authority: ISSUER, clientId: 'web-client', scope: 'openid email',
  logoutUrl: `${AUTH}/logout`, signupUrl: `${AUTH}/signup`,
};

const b64url = (o: object) => btoa(JSON.stringify(o)).replace(/=+$/, '').replace(/\+/g, '-')
  .replace(/\//g, '_');
const jwt = (claims: object) => `${b64url({ alg: 'RS256', kid: 'k' })}.${b64url(claims)}.sig`;

function provider() {
  const tokenRequests: URLSearchParams[] = [];
  vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input instanceof Request ? input.url : input);
    if (url === `${ISSUER}/.well-known/openid-configuration`) {
      return Response.json({
        issuer: ISSUER,
        authorization_endpoint: `${AUTH}/oauth2/authorize`,
        token_endpoint: `${AUTH}/oauth2/token`,
        jwks_uri: `${ISSUER}/.well-known/jwks.json`,
      });
    }
    if (url === `${AUTH}/oauth2/token`) {
      tokenRequests.push(new URLSearchParams(String(init?.body)));
      const now = Math.floor(Date.now() / 1000);
      return Response.json({
        id_token: jwt({ iss: ISSUER, aud: 'web-client', sub: 'u-1', email: 'ada@example.org',
                        iat: now, exp: now + 3600 }),
        access_token: jwt({ iss: ISSUER, client_id: 'web-client', sub: 'u-1', exp: now + 3600 }),
        refresh_token: 'refresh', token_type: 'Bearer', expires_in: 3600,
      });
    }
    return new Response('not found', { status: 404 });
  }));
  return tokenRequests;
}

function session(settings: OidcSettings = SETTINGS) {
  const went: string[] = [];
  const s = new OidcSession(settings, { origin: APP, store: new MemoryStorage(),
                                        navigate: (u) => { went.push(u); } });
  return { s, went };
}

describe('OidcSession', () => {
  it('signs up on the sign-up page and comes back signed in', async () => {
    const tokenRequests = provider();
    const { s, went } = session();
    await s.init();
    expect(s.getState().status).toBe('signedOut');

    await s.signUp('/account');
    const to = new URL(went[0]);
    expect(to.origin + to.pathname).toBe(`${AUTH}/signup`);
    expect(to.searchParams.get('client_id')).toBe('web-client');
    expect(to.searchParams.get('response_type')).toBe('code');
    expect(to.searchParams.get('redirect_uri')).toBe(`${APP}/callback`);
    expect(to.searchParams.get('code_challenge_method')).toBe('S256');
    expect(to.searchParams.get('code_challenge')).toBeTruthy();

    // Cognito confirms the email, then sends the browser back with a code.
    const back = await s.completeSignIn(`${APP}/callback?code=c0de&state=${to.searchParams.get('state')}`);
    expect(back).toBe('/account');
    expect(tokenRequests[0].get('code')).toBe('c0de');
    expect(tokenRequests[0].get('code_verifier')).toBeTruthy();
    expect(s.getState()).toEqual({ status: 'signedIn', email: 'ada@example.org', message: null });
    expect(s.headers().Authorization).toMatch(/^Bearer ey/);

    // Sign-out ends the session here and on Cognito's pages.
    await s.signOut();
    expect(s.getState().status).toBe('signedOut');
    expect(s.headers()).toEqual({});
    const out = new URL(went[1]);
    expect(out.origin + out.pathname).toBe(`${AUTH}/logout`);
    expect(out.searchParams.get('client_id')).toBe('web-client');
    expect(out.searchParams.get('logout_uri')).toBe(`${APP}/`);
  });

  it('signs in on the authorization endpoint, and keeps the return path on this site', async () => {
    provider();
    const { s, went } = session();
    await s.signIn('https://evil.example/');
    const to = new URL(went[0]);
    expect(to.origin + to.pathname).toBe(`${AUTH}/oauth2/authorize`);
    const back = await s.completeSignIn(`${APP}/callback?code=c0de&state=${to.searchParams.get('state')}`);
    expect(back).toBe('/explore');
    await s.signOut();
  });

  it('without a sign-up page, "Create an account" goes to sign-in', async () => {
    provider();
    const { s, went } = session({ ...SETTINGS, signupUrl: null });
    await s.signUp('/explore');
    expect(new URL(went[0]).pathname).toBe('/oauth2/authorize');
  });

  it('refuses a callback it did not start', async () => {
    provider();
    const { s } = session();
    await expect(s.completeSignIn(`${APP}/callback?code=c0de&state=forged`)).rejects.toThrow();
    expect(s.getState().status).not.toBe('signedIn');
  });

  it('ends a refused session, saying why', async () => {
    provider();
    const { s, went } = session();
    await s.signIn('/explore');
    await s.completeSignIn(`${APP}/callback?code=c0de&state=${new URL(went[0]).searchParams.get('state')}`);
    s.expire('invalid token: expired');
    expect(s.getState()).toEqual({ status: 'signedOut', email: null, message: 'invalid token: expired' });
    expect(s.headers()).toEqual({});
  });
});
