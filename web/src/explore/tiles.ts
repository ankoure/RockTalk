// The map's PMTiles archive (rocktalk/publish/build_tiles.py), read with range
// requests on this origin. Each data release has its own,
// /tiles/<release>/features.pmtiles, and GET /api/release says which is
// current (releaseTilesPath). In production CloudFront serves them from S3
// (#183), and they're public.
//
// Two ways it can be guarded, and the reader copes with both:
// - Relayed by the API (before #183, and in development): each request
//   carries the user's credentials, like any API call. A 401 renews them once.
// - From S3 through CloudFront with signed cookies (#184): the API sets the
//   cookies (POST /api/session/tiles), for a few hours, and the browser sends
//   them by itself. TileCookies gets them, renews them before they expire,
//   and once more after a 403. An API that answers 204 (signing off) or 404
//   (no such endpoint yet) means no cookies are needed.

import { FetchSource, type RangeResponse, type Source } from 'pmtiles';

import { ApiError, errorText, type Credentials } from '../api/client';
import type { TileSession } from '../api/types';

/** The pipeline's own archive: what an API without data releases serves. */
export const TILES_PATH = '/tiles/features.pmtiles';

/** The path of the current data release's archive: GET /api/release's
 *  `tiles_url` (#192). An API older than that field has only TILES_PATH.
 *  Throws ApiError if the API refuses. */
export async function releaseTilesPath(fetchRelease: () => Promise<Response>): Promise<string> {
  return (await releaseInfo(fetchRelease)).tilesPath;
}

export interface ReleaseInfo {
  tilesPath: string;
  /** The largest box /api/report lists the maps of, in km² (the release's
   *  `report_max_area_km2`). Null where there is no cap, or the API is older
   *  than the field: the API's own refusal is then the only word on it. */
  boxCapKm2: number | null;
}

/** What GET /api/release says the map needs: where its tiles are, and how
 *  large a box it may ask for. Throws ApiError if the API refuses. */
export async function releaseInfo(fetchRelease: () => Promise<Response>): Promise<ReleaseInfo> {
  const r = await fetchRelease();
  if (r.status === 404) return { tilesPath: TILES_PATH, boxCapKm2: null }; // an API without /api/release
  if (!r.ok) throw new ApiError(r.status, await errorText(r));
  const rel = await r.json() as { tiles_url?: string | null; report_max_area_km2?: number | null };
  const cap = rel.report_max_area_km2;
  return { tilesPath: rel.tiles_url || TILES_PATH, boxCapKm2: typeof cap === 'number' && cap > 0 ? cap : null };
}

/** The HTTP status in pmtiles' FetchSource error ("Bad response code: 403"). */
export function statusOf(err: unknown): number | null {
  const m = /Bad response code: (\d{3})/.exec(String((err as Error)?.message ?? err));
  return m ? +m[1] : null;
}

export class TileCookies {
  /** Bumped each time new cookies arrive. */
  generation = 0;
  private expiresAt = 0;
  private needed = true;
  private lastFetch = -Infinity;
  private inflight: Promise<boolean> | null = null;
  private timer: ReturnType<typeof setTimeout> | null = null;
  private readonly fetchSession: () => Promise<Response>;
  private readonly now: () => number;

  constructor(fetchSession: () => Promise<Response>, now: () => number = Date.now) {
    this.fetchSession = fetchSession;
    this.now = now;
  }

  /** Get cookies, and keep them fresh. False if none are needed. */
  start(): Promise<boolean> {
    return this.refresh();
  }

  stop() {
    if (this.timer) clearTimeout(this.timer);
    this.timer = null;
  }

  /** A tile request sent with the current cookies got a 403: get new ones,
   *  unless the API gave us these within the last minute and they haven't
   *  expired. Then the 403 has another cause (a missing object behind OAC),
   *  and asking again would only repeat it. True if there are new cookies. */
  after403(): Promise<boolean> {
    if (!this.needed) return Promise.resolve(false);
    if (this.inflight) return this.inflight;
    if (this.now() - this.lastFetch < 60_000 && this.expiresAt > this.now()) {
      return Promise.resolve(false);
    }
    return this.refresh().catch(() => false);
  }

  private refresh(): Promise<boolean> {
    this.inflight ??= this.fetchOnce().finally(() => { this.inflight = null; });
    return this.inflight;
  }

  private async fetchOnce(): Promise<boolean> {
    this.lastFetch = this.now();
    const r = await this.fetchSession();
    if (r.status === 204 || r.status === 404) {
      this.needed = false;
      return false;
    }
    if (!r.ok) throw new ApiError(r.status, await errorText(r));
    const body = (await r.json()) as TileSession;
    this.expiresAt = Date.parse(body.expires_at);
    this.generation++;
    this.schedule();
    return true;
  }

  private schedule() {
    this.stop();
    // Again when a quarter of their life is left: at least 30 s apart, and
    // within setTimeout's range (a longer delay fires at once).
    const delay = Math.min(2 ** 31 - 1, Math.max(30_000, (this.expiresAt - this.now()) * 0.75));
    this.timer = setTimeout(() => { void this.refresh().catch(() => undefined); }, delay);
  }
}

/** pmtiles' FetchSource with the user's credentials on each request, and one
 *  retry after a 401 (renewed credentials) or a 403 (new cookies). */
export class AuthedSource implements Source {
  private readonly inner: FetchSource;
  private readonly url: string;
  private readonly creds: Credentials;
  private readonly cookies: TileCookies;

  constructor(url: string, creds: Credentials, cookies: TileCookies, inner?: FetchSource) {
    this.url = url;
    this.creds = creds;
    this.cookies = cookies;
    this.inner = inner ?? new FetchSource(url, new Headers(), 'same-origin');
  }

  getKey(): string {
    return this.url;
  }

  async getBytes(offset: number, length: number, signal?: AbortSignal,
                 etag?: string): Promise<RangeResponse> {
    const send = () => {
      this.inner.setHeaders(new Headers(this.creds.headers()));
      return this.inner.getBytes(offset, length, signal, etag);
    };
    const generation = this.cookies.generation;
    try {
      return await send();
    } catch (err) {
      const status = statusOf(err);
      // Cookies that arrived while this request was out are worth a retry
      // without asking for more.
      if (status === 403 && (this.cookies.generation !== generation
                             || await this.cookies.after403())) return send();
      if (status === 401 && await this.creds.renew()) return send();
      throw err;
    }
  }
}
