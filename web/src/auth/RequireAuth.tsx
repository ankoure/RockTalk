import type { ReactNode } from 'react';
import { Navigate, useLocation } from 'react-router';

import { useSessionState } from './AuthProvider';

/** Reports and the account need a signed-in user (#181; the map doesn't):
 *  send anyone else to sign in, and back here afterwards. */
export function RequireAuth({ children }: { children: ReactNode }) {
  const { status } = useSessionState();
  const location = useLocation();
  if (status === 'loading') return <div className="page-message">Loading…</div>;
  if (status === 'signedOut') {
    return <Navigate to="/" replace state={{ returnTo: location.pathname + location.search }} />;
  }
  return <>{children}</>;
}
