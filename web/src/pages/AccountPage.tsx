// Account: who you are signed in as. The account is made by signing up on
// the landing page; the API creates its record on the first request with
// the login token (GET /api/me, #188). Usage limits and keys for your own
// scripts come with #189.

import { apiJson, apiUrl } from '../api/client';
import type { Me } from '../api/types';
import { useSession, useSessionState } from '../auth/AuthProvider';
import { SPONSORS_URL } from '../config';
import { useLoad } from '../hooks';

export function AccountPage() {
  const session = useSession();
  const { email } = useSessionState();
  // A session that has ended shows the sign-in page, not an error here.
  const me = useLoad((signal) => apiJson<Me>(session, apiUrl('/api/me'), { signal }), [session]);

  const account = me.status === 'ok' ? me.data : null;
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
