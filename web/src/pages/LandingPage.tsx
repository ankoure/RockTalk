// The one public page (#181: everything else needs a login). An account is
// free; Cognito's pages make it, confirm the email and send you back here
// signed in.

import { useState } from 'react';
import { Navigate, useLocation } from 'react-router';

import { useSession, useSessionState } from '../auth/AuthProvider';
import { safeReturnTo } from '../auth/session';
import { SPONSORS_URL } from '../config';

export function LandingPage() {
  const session = useSession();
  const { status, message } = useSessionState();
  const location = useLocation();
  const [going, setGoing] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const returnTo = safeReturnTo((location.state as { returnTo?: unknown } | null)?.returnTo);
  if (status === 'loading') return <div className="page-message">Loading…</div>;
  if (status === 'signedIn') return <Navigate to={returnTo} replace />;

  const go = (to: (returnTo: string) => Promise<void>) => {
    setGoing(true);
    setError(null);
    // Leaving for the login pages; if they can't be reached, say so here.
    to(returnTo).catch((e: unknown) => {
      setGoing(false);
      setError(`Could not reach the sign-in page: ${(e as Error).message ?? String(e)}`);
    });
  };

  return (
    <div className="landing">
      <h1>RockTalk</h1>
      <p className="lede">
        Geologic maps from the USGS National Geologic Map Database and the state geological surveys,
        on one map: what each map says about an area, the unit under any point, and a search across
        their unit descriptions.
      </p>
      {message && <p className="notice" role="status">{message}</p>}
      {error && <p className="notice" role="alert">{error}</p>}
      <div className="actions">
        <button type="button" className="primary" disabled={going}
                onClick={() => go((r) => session.signUp(r))}>
          Create a free account
        </button>
        <button type="button" disabled={going} onClick={() => go((r) => session.signIn(r))}>
          Sign in
        </button>
      </div>
      <p className="meta">
        Sign up with your email address. You confirm it with a code, and then you're in. There are
        no keys or tokens to copy.
      </p>
      <footer className="landing-footer">
        RockTalk is free and run on sponsorships. <a href={SPONSORS_URL}>Sponsor it on GitHub</a>.
      </footer>
    </div>
  );
}
