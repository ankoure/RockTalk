import type { FetchSource, RangeResponse } from 'pmtiles';
import { describe, expect, it, vi } from 'vitest';

import { ApiError, type Credentials } from '../api/client';
import { AuthedSource, TILES_PATH, TileCookies, releaseInfo, releaseTilesPath, statusOf } from './tiles';

const json = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } });

const bad = (status: number) => new Error(`Bad response code: ${status}`);

/** Stands in for pmtiles' FetchSource: answers from a script, records headers. */
class FakeFetch {
  sent: Headers[] = [];
  private answers: (RangeResponse | Error)[];
  constructor(...answers: (RangeResponse | Error)[]) { this.answers = answers; }
  private headers = new Headers();
  setHeaders(h: Headers) { this.headers = h; }
  async getBytes(): Promise<RangeResponse> {
    this.sent.push(new Headers(this.headers));
    const a = this.answers.shift();
    if (!a) throw new Error('no more answers');
    if (a instanceof Error) throw a;
    return a;
  }
}

function creds(token = 't1', renewTo: string | null = null): Credentials & { token: string } {
  const c = {
    token,
    headers: () => ({ Authorization: `Bearer ${c.token}` }),
    renew: vi.fn(async () => { if (!renewTo) return false; c.token = renewTo; return true; }),
    expire: vi.fn(),
  };
  return c;
}

const ok: RangeResponse = { data: new ArrayBuffer(4) };
const later = new Date(Date.now() + 12 * 3600_000).toISOString();

describe('statusOf', () => {
  it("reads the status from pmtiles' error", () => {
    expect(statusOf(bad(403))).toBe(403);
    expect(statusOf(new Error('Wrong magic number'))).toBeNull();
  });
});

describe('TileCookies', () => {
  it('needs no cookies when the API says 204 or has no endpoint', async () => {
    for (const status of [204, 404]) {
      const tc = new TileCookies(async () => new Response(null, { status }));
      expect(await tc.start()).toBe(false);
      expect(await tc.after403()).toBe(false);
      tc.stop();
    }
  });

  it('gets cookies once for several 403s at the same time', async () => {
    let calls = 0;
    let now = Date.now();
    const tc = new TileCookies(async () => { calls++; return json({ expires_at: later, resource: 'r' }); },
                               () => now);
    await tc.start();
    expect(tc.generation).toBe(1);
    now += 61_000; // past the minute in which a 403 is taken as not about cookies
    const [a, b, c] = await Promise.all([tc.after403(), tc.after403(), tc.after403()]);
    expect([a, b, c]).toEqual([true, true, true]);
    expect(calls).toBe(2);
    expect(tc.generation).toBe(2);
    tc.stop();
  });

  it("doesn't ask again for a 403 right after fresh cookies", async () => {
    let calls = 0;
    const tc = new TileCookies(async () => { calls++; return json({ expires_at: later, resource: 'r' }); });
    await tc.start();
    expect(await tc.after403()).toBe(false);
    expect(calls).toBe(1);
    tc.stop();
  });

  it('renews them when a quarter of their life is left', async () => {
    vi.useFakeTimers();
    try {
      const start = Date.now();
      let calls = 0;
      const expiry = new Date(start + 4000_000).toISOString();
      const tc = new TileCookies(async () => { calls++; return json({ expires_at: expiry, resource: 'r' }); });
      await tc.start();
      await vi.advanceTimersByTimeAsync(2999_000);
      expect(calls).toBe(1);
      await vi.advanceTimersByTimeAsync(2_000);
      expect(calls).toBe(2);
      tc.stop();
    } finally {
      vi.useRealTimers();
    }
  });

  it('keeps a far-off expiry within setTimeout', async () => {
    vi.useFakeTimers();
    try {
      let calls = 0;
      const tc = new TileCookies(async () => { calls++; return json({ expires_at: '2999-01-01T00:00:00Z', resource: 'r' }); });
      await tc.start();
      await vi.advanceTimersByTimeAsync(60_000);
      expect(calls).toBe(1);
      tc.stop();
    } finally {
      vi.useRealTimers();
    }
  });

  it('throws on other errors', async () => {
    const tc = new TileCookies(async () => json({ detail: 'nope' }, 500));
    await expect(tc.start()).rejects.toThrow('nope');
  });
});

describe('AuthedSource', () => {
  const source = (inner: FakeFetch, c: Credentials, tc: TileCookies) =>
    new AuthedSource('https://x/tiles/features.pmtiles', c, tc, inner as unknown as FetchSource);

  it('sends the credentials on each request', async () => {
    const inner = new FakeFetch(ok);
    const src = source(inner, creds(), new TileCookies(async () => new Response(null, { status: 204 })));
    expect(src.getKey()).toBe('https://x/tiles/features.pmtiles');
    await src.getBytes(0, 16384);
    expect(inner.sent[0].get('Authorization')).toBe('Bearer t1');
  });

  it('retries once with new cookies after a 403', async () => {
    let now = Date.now();
    const tc = new TileCookies(async () => json({ expires_at: later, resource: 'r' }), () => now);
    await tc.start();
    now += 120_000;
    const inner = new FakeFetch(bad(403), ok);
    await expect(source(inner, creds(), tc).getBytes(0, 10)).resolves.toBe(ok);
    expect(inner.sent.length).toBe(2);
    expect(tc.generation).toBe(2);
    tc.stop();
  });

  it('retries without asking when cookies changed while the request was out', async () => {
    const fetchSession = vi.fn(async () => json({ expires_at: later, resource: 'r' }));
    const tc = new TileCookies(fetchSession);
    await tc.start();
    const inner = new FakeFetch(ok);
    const realGet = inner.getBytes.bind(inner);
    let first = true;
    inner.getBytes = async () => {
      if (first) { first = false; tc.generation++; throw bad(403); } // new cookies arrived meanwhile
      return realGet();
    };
    await expect(source(inner, creds(), tc).getBytes(0, 10)).resolves.toBe(ok);
    expect(fetchSession).toHaveBeenCalledTimes(1);
    tc.stop();
  });

  it("gives up on a 403 that new cookies don't explain", async () => {
    const tc = new TileCookies(async () => json({ expires_at: later, resource: 'r' }));
    await tc.start();
    const inner = new FakeFetch(bad(403));
    await expect(source(inner, creds(), tc).getBytes(0, 10)).rejects.toThrow('403');
    tc.stop();
  });

  it('renews the login token after a 401 and retries with it', async () => {
    const c = creds('old', 'new');
    const inner = new FakeFetch(bad(401), ok);
    const tc = new TileCookies(async () => new Response(null, { status: 204 }));
    await expect(source(inner, c, tc).getBytes(0, 10)).resolves.toBe(ok);
    expect(inner.sent.map((h) => h.get('Authorization'))).toEqual(['Bearer old', 'Bearer new']);
  });

  it('passes a 401 on when the token can’t be renewed', async () => {
    const inner = new FakeFetch(bad(401));
    const tc = new TileCookies(async () => new Response(null, { status: 204 }));
    await expect(source(inner, creds(), tc).getBytes(0, 10)).rejects.toThrow('401');
  });
});

describe('releaseTilesPath', () => {
  it("is the current release's tiles_url", async () => {
    const path = await releaseTilesPath(async () =>
      json({ id: '20261122-153000', tiles_url: '/tiles/20261122-153000/features.pmtiles' }));
    expect(path).toBe('/tiles/20261122-153000/features.pmtiles');
  });

  it('is the one archive when the API has no tiles_url or no /api/release', async () => {
    expect(await releaseTilesPath(async () => json({ id: null }))).toBe(TILES_PATH);
    expect(await releaseTilesPath(async () => json({ detail: 'Not Found' }, 404))).toBe(TILES_PATH);
  });

  it('gives the largest box a report takes, where the API says', async () => {
    const info = await releaseInfo(async () => json({ tiles_url: '/tiles/r/features.pmtiles', report_max_area_km2: 250000 }));
    expect(info).toEqual({ tilesPath: '/tiles/r/features.pmtiles', boxCapKm2: 250000 });
    // No cap, an older API, no /api/release: the API's refusal is the only word.
    expect((await releaseInfo(async () => json({ report_max_area_km2: null }))).boxCapKm2).toBeNull();
    expect((await releaseInfo(async () => json({ id: 'r' }))).boxCapKm2).toBeNull();
    expect((await releaseInfo(async () => json({}, 404))).boxCapKm2).toBeNull();
  });

  it('throws when the API refuses', async () => {
    await expect(releaseTilesPath(async () => json({ detail: 'release missing' }, 503)))
      .rejects.toBeInstanceOf(ApiError);
  });
});
