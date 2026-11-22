// Build-time settings (web/.env.example).

export interface OidcSettings {
  authority: string;
  clientId: string;
  scope: string;
  /** For providers without an end_session_endpoint, such as Cognito. */
  logoutUrl: string | null;
}

type Env = Record<string, string | boolean | undefined>;

const str = (v: string | boolean | undefined) => (typeof v === 'string' ? v.trim() : '');

/** Login settings, or null when the build has none: then the app signs in
 *  with an API key, which is for development. */
export function oidcSettings(env: Env = import.meta.env): OidcSettings | null {
  const authority = str(env.VITE_AUTH_AUTHORITY);
  const clientId = str(env.VITE_AUTH_CLIENT_ID);
  if (!authority || !clientId) return null;
  return {
    authority,
    clientId,
    scope: str(env.VITE_AUTH_SCOPE) || 'openid email',
    logoutUrl: str(env.VITE_AUTH_LOGOUT_URL) || null,
  };
}
