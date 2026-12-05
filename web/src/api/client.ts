// Calls to the RockTalk API, with the signed-in user's credentials.
//
// A 401 means the credentials were refused: an expired or revoked login
// token. The session gets one chance to renew them (a refresh token), and
// the request is retried once; if it can't, the session ends and
// the call throws AuthError, which sends the app back to the sign-in page.

export interface Credentials {
  /** Headers that carry the credentials: Authorization. */
  headers(): Record<string, string>;
  /** After a 401: get fresh credentials. False if there are none to be had. */
  renew(): Promise<boolean>;
  /** The credentials are no good: end the session, saying why. */
  expire(reason: string): void;
}

export class ApiError extends Error {
  readonly status: number;
  constructor(status: number, message: string) {
    super(message);
    this.name = 'ApiError';
    this.status = status;
  }
}

export class AuthError extends ApiError {
  constructor(message: string) {
    super(401, message);
    this.name = 'AuthError';
  }
}

/** A cancelled request, or a session that ended: nothing to tell the user here. */
export const isIgnorable = (e: unknown): boolean =>
  (e as Error | null)?.name === 'AbortError' || e instanceof AuthError;

type Param = string | number | boolean | null | undefined | readonly (string | number)[];

/** An API URL on this origin, with the given query parameters; arrays repeat
 *  the parameter, and null or undefined leave it out. */
export function apiUrl(path: string, params: Record<string, Param> = {},
                       origin: string = window.location.origin): URL {
  const url = new URL(path, origin);
  for (const [k, v] of Object.entries(params)) {
    if (v == null || v === '') continue;
    if (Array.isArray(v)) for (const x of v) url.searchParams.append(k, String(x));
    else url.searchParams.set(k, String(v));
  }
  return url;
}

/** FastAPI errors are {"detail": "..."}: the message, not the JSON. */
export async function errorText(r: Response): Promise<string> {
  const body = await r.text();
  try {
    const detail = JSON.parse(body).detail;
    if (typeof detail === 'string') return detail;
  } catch {
    // not JSON
  }
  return body || `${r.status} ${r.statusText}`.trim();
}

export async function apiFetch(creds: Credentials, url: string | URL,
                               init: RequestInit = {}): Promise<Response> {
  const send = () => fetch(url, { ...init, headers: { ...init.headers as Record<string, string>,
                                                      ...creds.headers() } });
  let r = await send();
  if (r.status === 401 && await creds.renew()) r = await send();
  if (r.status === 401) {
    const message = await errorText(r);
    creds.expire(message);
    throw new AuthError(message);
  }
  return r;
}

/** apiFetch, then the JSON body; any other error status throws ApiError. */
export async function apiJson<T>(creds: Credentials, url: string | URL,
                                 init: RequestInit = {}): Promise<T> {
  const r = await apiFetch(creds, url, init);
  if (!r.ok) throw new ApiError(r.status, await errorText(r));
  return await r.json() as T;
}
