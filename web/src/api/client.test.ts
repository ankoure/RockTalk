import { afterEach, describe, expect, it, vi } from 'vitest';

import {
  ApiError, AuthError, apiFetch, apiJson, apiUrl, errorText, isIgnorable, type Credentials,
} from './client';

const ORIGIN = 'https://rocktalk.example';

function creds(renews: boolean) {
  let token = 'old';
  const c: Credentials & { expired: string | null } = {
    expired: null,
    headers: () => ({ Authorization: `Bearer ${token}` }),
    renew: vi.fn(async () => { if (renews) token = 'new'; return renews; }),
    expire: (reason: string) => { c.expired = reason; },
  };
  return c;
}

afterEach(() => { vi.unstubAllGlobals(); });

describe('apiUrl', () => {
  it('sets parameters, repeats arrays, leaves out empty ones', () => {
    const u = apiUrl('/api/units', { q: 'till', limit: 100, bbox: undefined, classification: '',
                                     source: ['gems_dmu', 'manual'] }, ORIGIN);
    expect(u.toString()).toBe(`${ORIGIN}/api/units?q=till&limit=100&source=gems_dmu&source=manual`);
  });
});

describe('errorText', () => {
  it("shows FastAPI's detail, or the body", async () => {
    expect(await errorText(new Response('{"detail":"invalid bbox"}', { status: 400 }))).toBe('invalid bbox');
    expect(await errorText(new Response('plain', { status: 500 }))).toBe('plain');
    expect(await errorText(new Response('{"detail":[{"msg":"x"}]}', { status: 422 })))
      .toBe('{"detail":[{"msg":"x"}]}');
  });
});

describe('apiFetch', () => {
  it('renews after a 401 and retries once', async () => {
    const seen: string[] = [];
    vi.stubGlobal('fetch', vi.fn(async (_url: string, init: RequestInit) => {
      const auth = (init.headers as Record<string, string>).Authorization;
      seen.push(auth);
      return new Response('{}', { status: auth === 'Bearer new' ? 200 : 401 });
    }));
    const c = creds(true);
    const r = await apiFetch(c, `${ORIGIN}/api/report`, { headers: { Accept: 'application/json' } });
    expect(r.status).toBe(200);
    expect(seen).toEqual(['Bearer old', 'Bearer new']);
    expect(c.expired).toBeNull();
  });

  it('ends the session when the credentials stay refused', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => new Response('{"detail":"invalid or revoked API key"}',
                                                          { status: 401 })));
    const c = creds(false);
    await expect(apiFetch(c, `${ORIGIN}/api/report`)).rejects.toBeInstanceOf(AuthError);
    expect(c.expired).toBe('invalid or revoked API key');
  });

  it('apiJson throws ApiError on other errors, with the message', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => new Response('{"detail":"bbox covers too much"}',
                                                          { status: 400 })));
    const err = await apiJson<unknown>(creds(false), `${ORIGIN}/api/report`)
      .then(() => null, (e: ApiError) => e);
    expect(err).toBeInstanceOf(ApiError);
    expect(err).not.toBeInstanceOf(AuthError);
    expect(err?.status).toBe(400);
    expect(err?.message).toBe("bbox covers too much");
  });
});

describe('isIgnorable', () => {
  it('is a cancelled request or a session that ended', () => {
    expect(isIgnorable(new DOMException('The operation was aborted.', 'AbortError'))).toBe(true);
    expect(isIgnorable(new AuthError('Sign in again'))).toBe(true);
  });

  it('is not any other failure', () => {
    expect(isIgnorable(new ApiError(500, 'It broke'))).toBe(false);
    expect(isIgnorable(new ApiError(401, 'Not an AuthError'))).toBe(false);
    expect(isIgnorable(new TypeError('Failed to fetch'))).toBe(false);
    expect(isIgnorable(null)).toBe(false);
    expect(isIgnorable('AbortError')).toBe(false);
  });
});
