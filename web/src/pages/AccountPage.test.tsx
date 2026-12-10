// @vitest-environment jsdom
// The account page: who you are signed in as, from /api/me.
import { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { AuthProvider } from '../auth/AuthProvider';
import type { Session } from '../auth/session';
import { AccountPage } from './AccountPage';

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

let el: HTMLDivElement;
let root: Root;

function fakeSession() {
  const state = { status: 'signed-in', email: 'from-the-token@example.org', message: null };
  return {
    getState: () => state,
    subscribe: () => () => {},
    init: async () => {},
    headers: () => ({ Authorization: 'Bearer t' }),
    renew: vi.fn(async () => false),
    expire: vi.fn(),
    signOut: vi.fn(async () => {}),
  } as unknown as Session & { expire: ReturnType<typeof vi.fn> };
}

const answer = (status: number, body: unknown) => new Response(JSON.stringify(body), { status });

async function open(session: Session, response: Response | Error) {
  const fetched = vi.fn(async () => {
    if (response instanceof Error) throw response;
    return response;
  });
  vi.stubGlobal('fetch', fetched);
  await act(async () => root.render(<AuthProvider session={session}><AccountPage /></AuthProvider>));
  return fetched;
}

beforeEach(() => {
  el = document.createElement('div');
  document.body.append(el);
  root = createRoot(el);
});

afterEach(() => {
  act(() => root.unmount());
  el.remove();
  vi.unstubAllGlobals();
});

describe('AccountPage', () => {
  it('shows the account /api/me gives', async () => {
    const fetched = await open(fakeSession(), answer(200, { email: 'me@example.org', user_id: 'u-1' }));
    const [url, init] = fetched.mock.calls[0] as unknown as [URL, RequestInit];
    expect(String(url)).toMatch(/\/api\/me$/);
    expect(init.signal).toBeInstanceOf(AbortSignal);
    expect(el.querySelector('dl')!.textContent).toBe('Emailme@example.orgAccount idu-1');
    expect(el.querySelector('.notice')).toBeNull();
  });

  it("shows the token's email and the reason when the account can't be loaded", async () => {
    await open(fakeSession(), answer(503, { detail: 'The database is away' }));
    expect(el.querySelector('dl')!.textContent).toBe('Emailfrom-the-token@example.org');
    expect(el.querySelector('.notice')!.textContent).toBe('Could not load your account: The database is away');
  });

  it('shows no error when the session has ended', async () => {
    // The app shows the sign-in page for this; the page used to add
    // "Could not load your account: Sign in again" under it.
    const session = fakeSession();
    await open(session, answer(401, { detail: 'Sign in again' }));
    expect(session.expire).toHaveBeenCalledWith('Sign in again');
    expect(el.querySelector('.notice')).toBeNull();
  });

  it('cancels the request when the page is left', async () => {
    const fetched = await open(fakeSession(), answer(200, { email: 'me@example.org' }));
    const { signal } = (fetched.mock.calls[0] as unknown as [URL, RequestInit])[1];
    expect(signal!.aborted).toBe(false);
    act(() => root.render(<p>elsewhere</p>));
    expect(signal!.aborted).toBe(true);
  });
});
