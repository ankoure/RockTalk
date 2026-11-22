// Account: who you are signed in as. Plans, usage and API keys come with
// #189 and #190.

import { useEffect, useState } from 'react';

import { apiFetch, apiUrl, errorText } from '../api/client';
import type { Me } from '../api/types';
import { useSession, useSessionState } from '../auth/AuthProvider';

type MeState = { status: 'loading' } | { status: 'ok'; me: Me } | { status: 'none' }
  | { status: 'error'; message: string };

export function AccountPage() {
  const session = useSession();
  const { email } = useSessionState();
  const [me, setMe] = useState<MeState>({ status: 'loading' });

  useEffect(() => {
    let live = true;
    (async () => {
      try {
        const r = await apiFetch(session, apiUrl('/api/me'));
        // 404: an API from before accounts (#188).
        const next: MeState = r.status === 404 ? { status: 'none' }
          : r.ok ? { status: 'ok', me: await r.json() as Me }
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
        <dt>Signed in with</dt>
        <dd>{session.mode === 'oidc' ? 'your RockTalk login'
          : `an API key${account?.api_key_name ? ` (${account.api_key_name})` : ''}`}</dd>
        {account?.user_id && <><dt>Account id</dt><dd><code>{account.user_id}</code></dd></>}
      </dl>
      {me.status === 'error' && <p className="notice">Could not load your account: {me.message}</p>}
      <p className="meta">Your plan, usage and API keys will be shown here.</p>
      <button type="button" onClick={() => void session.signOut()}>Sign out</button>
    </div>
  );
}
