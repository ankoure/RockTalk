// Where the identity provider sends the browser back with a code.

import { useEffect, useRef, useState } from 'react';
import { Link, useNavigate } from 'react-router';

import { useSession } from '../auth/AuthProvider';

export function CallbackPage() {
  const session = useSession();
  const navigate = useNavigate();
  const [error, setError] = useState<string | null>(null);
  const started = useRef(false);

  useEffect(() => {
    // A code can be exchanged once; React's development mode runs effects twice.
    if (started.current) return;
    started.current = true;
    session.completeSignIn()
      .then((to) => navigate(to, { replace: true }))
      .catch((e: unknown) => setError((e as Error).message ?? String(e)));
  }, [session, navigate]);

  if (error) {
    return <div className="page-message">Sign-in failed: {error}. <Link to="/">Try again</Link>.</div>;
  }
  return <div className="page-message">Signing in…</div>;
}
