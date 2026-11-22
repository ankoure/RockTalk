// The one public page (#181: everything else needs a login).

import { useState } from 'react';
import { Navigate, useLocation } from 'react-router';

import { useSession, useSessionState } from '../auth/AuthProvider';
import { safeReturnTo } from '../auth/session';

function ApiKeyForm({ onKey }: { onKey(key: string): void }) {
  const [key, setKey] = useState('');
  return (
    <form className="key-form" onSubmit={(e) => { e.preventDefault(); if (key.trim()) onKey(key); }}>
      <label htmlFor="api-key">API key</label>
      <input id="api-key" type="password" autoComplete="off" placeholder="rt_…" value={key}
             onChange={(e) => setKey(e.target.value)} />
      <button type="submit">Sign in</button>
      <p className="meta">
        This build has no login settings, so it signs in with an API key (development only). It is
        kept in this browser until you sign out.
      </p>
    </form>
  );
}

export function LandingPage() {
  const session = useSession();
  const { status, message } = useSessionState();
  const location = useLocation();
  const returnTo = safeReturnTo((location.state as { returnTo?: unknown } | null)?.returnTo);
  if (status === 'loading') return <div className="page-message">Loading…</div>;
  if (status === 'signedIn') return <Navigate to={returnTo} replace />;
  return (
    <div className="landing">
      <h1>RockTalk</h1>
      <p className="lede">
        Geologic maps from the USGS National Geologic Map Database and the state geological surveys,
        on one map: what each map says about an area, the unit under any point, and a search across
        their unit descriptions.
      </p>
      {message && <p className="notice" role="status">{message}</p>}
      {session.mode === 'oidc'
        ? <button type="button" className="primary" onClick={() => void session.signIn(returnTo)}>
            Sign in or create an account
          </button>
        : <ApiKeyForm onKey={(k) => session.signInWithKey(k)} />}
    </div>
  );
}
