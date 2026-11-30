import { NavLink, Outlet } from 'react-router';

import { useSession, useSessionState } from '../auth/AuthProvider';
import { useSignIn } from '../auth/SignIn';

/** The app's header around its pages. Explore is public; signed out, the
 *  header offers an account instead of the pages that need one. */
export function Layout() {
  const session = useSession();
  const { status, email } = useSessionState();
  const { go, going, error } = useSignIn();
  return (
    <div className="shell">
      <header className="topbar">
        <NavLink to="/explore" className="brand">RockTalk</NavLink>
        <nav aria-label="Main">
          <NavLink to="/explore">Explore</NavLink>
          {status === 'signedIn' && <>
            <NavLink to="/reports">Reports</NavLink>
            <NavLink to="/account">Account</NavLink>
          </>}
        </nav>
        {status === 'signedIn' && (
          <div className="who signed-in">
            <span className="email">{email}</span>
            <button type="button" className="secondary" onClick={() => void session.signOut()}>Sign out</button>
          </div>
        )}
        {status === 'signedOut' && (
          <div className="who">
            {error && <span className="inline-error" role="alert" title={error}>Sign-in page unreachable</span>}
            <button type="button" className="secondary" disabled={going} onClick={() => go('signIn')}>
              Sign in
            </button>
            <button type="button" className="primary signup" disabled={going} onClick={() => go('signUp')}>
              Create a free account
            </button>
          </div>
        )}
      </header>
      {/* Pages decide what to show by whether you're signed in: wait to know. */}
      <main className="shell-main">
        {status === 'loading' ? <div className="page-message">Loading…</div> : <Outlet />}
      </main>
    </div>
  );
}
