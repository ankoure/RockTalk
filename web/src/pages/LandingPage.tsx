// The front door. The map needs no account, so it's the first thing offered;
// an account is free, and Cognito's pages make it, confirm the email and send
// you back signed in. Signed in, this page goes straight to the map. A page
// that needs an account (Reports, Account) sends you here to sign in first.

import { Link, Navigate, useLocation } from 'react-router';

import { useSessionState } from '../auth/AuthProvider';
import { safeReturnTo } from '../auth/session';
import { useSignIn } from '../auth/SignIn';
import { SPONSORS_URL } from '../config';

export function LandingPage() {
  const { status, message } = useSessionState();
  const location = useLocation();
  const { go, going, error } = useSignIn();
  const asked = (location.state as { returnTo?: unknown } | null)?.returnTo;
  const returnTo = safeReturnTo(asked);
  if (status === 'loading') return <div className="page-message">Loading…</div>;
  if (status === 'signedIn') return <Navigate to={returnTo} replace />;
  // Sent here by a page that needs an account: signing in is the point.
  const forPage = asked != null;
  const pageName = returnTo.startsWith('/reports') ? 'your reports'
    : returnTo.startsWith('/account') ? 'your account' : 'that page';

  return (
    <div className="landing">
      <h1>RockTalk</h1>
      <p className="lede">
        Geologic maps from the USGS National Geologic Map Database and the state geological surveys,
        on one map: what each map says about an area, the unit under any point, and a search across
        their unit descriptions.
      </p>
      {message && <p className="notice" role="status">{message}</p>}
      {forPage && !message && <p className="notice" role="status">Sign in to see {pageName}.</p>}
      {error && <p className="notice" role="alert">{error}</p>}
      <div className="actions">
        {!forPage && <Link to="/explore" className="button primary">Explore the map</Link>}
        <button type="button" className={forPage ? 'primary' : 'secondary'} disabled={going}
                onClick={() => go('signUp', returnTo)}>
          Create a free account
        </button>
        <button type="button" className="secondary" disabled={going} onClick={() => go('signIn', returnTo)}>
          Sign in
        </button>
      </div>
      <p className="meta">
        <Link to="/explore">The map</Link> is open to everyone, with no account. A free account lets
        you draw a box for a report of the maps in it, search unit descriptions, and keep reports to
        download. You sign up with your email address and confirm it with a code; there are no keys
        or tokens to copy.
      </p>
      <footer className="landing-footer">
        RockTalk is free and run on sponsorships. <a href={SPONSORS_URL}>Sponsor it on GitHub</a>.
      </footer>
    </div>
  );
}
