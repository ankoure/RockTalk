// Build-time settings (web/.env.example).

/** RockTalk is funded by sponsors (README, "Support RockTalk"). */
export const SPONSORS_URL = 'https://github.com/sponsors/ankoure';

export interface OidcSettings {
  authority: string;
  clientId: string;
  scope: string;
  /** For providers without an end_session_endpoint, such as Cognito. */
  logoutUrl: string | null;
  /** A sign-up page that takes the same parameters as the authorization
   *  endpoint, such as Cognito's /signup. Without one, "Create an account"
   *  goes to the sign-in page, which links to sign-up itself. */
  signupUrl: string | null;
}

type Env = Record<string, string | boolean | undefined>;

const str = (v: string | boolean | undefined) => (typeof v === 'string' ? v.trim() : '');

/** The settings every login needs. vite.config.ts refuses to build without them. */
export const REQUIRED_SETTINGS = ['VITE_AUTH_AUTHORITY', 'VITE_AUTH_CLIENT_ID'] as const;

/** Login settings, or null when the build has none. */
export function oidcSettings(env: Env = import.meta.env): OidcSettings | null {
  const authority = str(env.VITE_AUTH_AUTHORITY);
  const clientId = str(env.VITE_AUTH_CLIENT_ID);
  if (!authority || !clientId) return null;
  return {
    authority,
    clientId,
    scope: str(env.VITE_AUTH_SCOPE) || 'openid email',
    logoutUrl: str(env.VITE_AUTH_LOGOUT_URL) || null,
    signupUrl: str(env.VITE_AUTH_SIGNUP_URL) || null,
  };
}
