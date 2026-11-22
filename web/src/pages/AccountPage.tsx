// Account: who you are signed in as. The account is made by signing up on
// the landing page; the API creates its record on the first request with
// the login token (GET /api/me, #188). Usage limits and keys for your own
// scripts come with #189.

import { useEffect, useState } from 'react';

import { apiFetch, apiUrl, errorText } from '../api/client';
import type { Me } from '../api/types';
import { useSession, useSessionState } from '../auth/AuthProvider';
import { SPONSORS_URL } from '../config';

type MeState = { status: 'loading' } | { status: 'ok'; me: Me } | { status: 'error'; message: string };

export function AccountPage() {
  const session = useSession();
  const { email } = useSessionState();
  const [me, setMe] = useState<MeState>({ status: 'loading' });

  useEffect(() => {
    let live = true;
    (async () => {
      try {
        const r = await apiFetch(session, apiUrl('/api/me'));
        const next: MeState = r.ok ? { status: 'ok', me: await r.json() as Me }
          : { status: 'error', message: await errorText(r) };
        if (live) setMe(next);
      } catch (e) {
        if (live) setMe({ status: 'error', message: (e as Error).message });
      }
    })();
    return () => { live = false; };
  }, [session]);

  const account = me.status === 'ok' ? me.me : null;
  return (
    <div className="page">
      <h1>Account</h1>
      <dl className="facts">
        <dt>Email</dt><dd>{account?.email ?? email ?? '—'}</dd>
        {account?.user_id && <><dt>Account id</dt><dd><code>{account.user_id}</code></dd></>}
      </dl>
      {me.status === 'error' && <p className="notice">Could not load your account: {me.message}</p>}
      <p className="meta">
        Your password, and resetting it, are handled on the sign-in page. Usage limits and API keys
        for your own scripts will be shown here.
      </p>
      <p className="meta">
        RockTalk is free and run on sponsorships. <a href={SPONSORS_URL}>Sponsor it on GitHub</a>.
      </p>
      <button type="button" className="spaced" onClick={() => void session.signOut()}>Sign out</button>
    </div>
  );
}
