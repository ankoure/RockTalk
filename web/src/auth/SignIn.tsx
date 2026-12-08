// Sending someone to sign in from wherever they are, and back again.
//
// The map is public: anyone can pan, zoom and click a unit. Reports, unit
// search and what the API holds behind its terms (#182) need a free account,
// and where the app asks for one it offers both buttons and comes back to
// the same place, the map's view included.

import { useCallback, useEffect, useState, type ReactNode } from 'react';

import { useSession } from './AuthProvider';

/** Where the browser is, with the map's view (its `#map=` hash). */
export const here = () => window.location.pathname + window.location.search + window.location.hash;

export type SignInHow = 'signIn' | 'signUp';

/** Leave for the sign-in or sign-up page, coming back to `returnTo` (by
 *  default, here). If the page can't be reached, `error` says so. */
export function useSignIn() {
  const session = useSession();
  const [going, setGoing] = useState(false);
  const [error, setError] = useState<string | null>(null);

  // Back from the sign-in page with the browser's Back button: the page comes
  // back as it was left, buttons disabled, unless they're turned on again.
  useEffect(() => {
    const shown = (e: PageTransitionEvent) => { if (e.persisted) setGoing(false); };
    window.addEventListener('pageshow', shown);
    return () => window.removeEventListener('pageshow', shown);
  }, []);

  const go = useCallback((how: SignInHow, returnTo: string = here()) => {
    setGoing(true);
    setError(null);
    (how === 'signUp' ? session.signUp(returnTo) : session.signIn(returnTo)).catch((e: unknown) => {
      setGoing(false);
      setError(`Could not reach the sign-in page: ${(e as Error).message ?? String(e)}`);
    });
  }, [session]);

  return { go, going, error };
}

/** What a feature needs an account for, and the two ways to get one.
 *  `returnTo` is asked for on the click, so it has the map's latest view. */
export function SignInPrompt({ children, returnTo = here, className = '', returning = false }: {
  children: ReactNode; returnTo?: () => string; className?: string;
  /** The reader has an account (a sign-in that ended, a report of theirs):
   *  "Sign in" leads. */
  returning?: boolean;
}) {
  const { go, going, error } = useSignIn();
  const signUp = (
    <button type="button" className={returning ? 'secondary' : 'primary'} disabled={going}
            onClick={() => go('signUp', returnTo())}>
      Create a free account
    </button>
  );
  const signIn = (
    <button type="button" className={returning ? 'primary' : 'secondary'} disabled={going}
            onClick={() => go('signIn', returnTo())}>
      Sign in
    </button>
  );
  return (
    <section className={`signin-prompt ${className}`.trim()} aria-label="Sign in">
      <div className="signin-text">{children}</div>
      <div className="save-row">
        {returning ? <>{signIn}{signUp}</> : <>{signUp}{signIn}</>}
      </div>
      {error && <p className="notice" role="alert">{error}</p>}
    </section>
  );
}
