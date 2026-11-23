import { NavLink, Outlet } from 'react-router';

import { useSession, useSessionState } from '../auth/AuthProvider';

export function Layout() {
  const session = useSession();
  const { email } = useSessionState();
  return (
    <div className="shell">
      <header className="topbar">
        <NavLink to="/explore" className="brand">RockTalk</NavLink>
        <nav aria-label="Main">
          <NavLink to="/explore">Explore</NavLink>
          <NavLink to="/reports">Reports</NavLink>
          <NavLink to="/account">Account</NavLink>
        </nav>
        <div className="who">
          <span className="email">{email}</span>
          <button type="button" onClick={() => void session.signOut()}>Sign out</button>
        </div>
      </header>
      <main className="shell-main"><Outlet /></main>
    </div>
  );
}
