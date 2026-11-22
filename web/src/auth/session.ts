// Who is signed in, and the credentials the API calls send.
//
// People sign in with a RockTalk account: OpenID Connect, the authorization
// code flow with PKCE, through the identity provider's own pages (Cognito's
// managed login, #188), which also make the account and confirm its email.
// The app sends the access token as `Authorization: Bearer`. Nobody handles an
// API key in the browser.
//
// Tokens are kept in localStorage so a new tab or a restart stays signed in.
// The access token lasts an hour and is renewed with the refresh token
// (30 days with Cognito) before it expires.

import {
  OidcClient, UserManager, WebStorageStateStore, type OidcClientSettings, type User,
} from 'oidc-client-ts';

import type { Credentials } from '../api/client';
import { oidcSettings, REQUIRED_SETTINGS, type OidcSettings } from '../config';

export type SessionStatus = 'loading' | 'signedOut' | 'signedIn';

export interface SessionState {
  status: SessionStatus;
  email: string | null;
  /** Why the last session ended, for the sign-in page. */
  message: string | null;
}

export interface Session extends Credentials {
  getState(): SessionState;
  subscribe(listener: () => void): () => void;
  /** Restore a saved session. */
  init(): Promise<void>;
  /** Go to the identity provider's sign-in page. */
  signIn(returnTo: string): Promise<void>;
  /** Go to its sign-up page: a new account comes back signed in. */
  signUp(returnTo: string): Promise<void>;
  /** Finish signing in on /callback; the path to go back to. */
  completeSignIn(url?: string): Promise<string>;
  signOut(): Promise<void>;
}

/** Only a path on this site: an open redirect otherwise. */
export function safeReturnTo(path: unknown, fallback = '/explore'): string {
  return typeof path === 'string' && path.startsWith('/') && !path.startsWith('//')
    && !path.startsWith('/\\') ? path : fallback;
}

export interface SessionOptions {
  origin?: string;
  store?: Storage;
  /** How to send the browser to the identity provider. */
  navigate?: (url: string) => void;
}

export class OidcSession implements Session {
  private state: SessionState = { status: 'loading', email: null, message: null };
  private listeners = new Set<() => void>();
  private readonly um: UserManager;
  private user: User | null = null;
  private renewing: Promise<boolean> | null = null;
  private readonly settings: OidcSettings;
  private readonly origin: string;
  private readonly client: OidcClientSettings;
  private readonly navigate: (url: string) => void;

  constructor(settings: OidcSettings, {
    origin = window.location.origin,
    store = window.localStorage,
    navigate = (url) => window.location.assign(url),
  }: SessionOptions = {}) {
    this.settings = settings;
    this.origin = origin;
    this.navigate = navigate;
    this.client = {
      authority: settings.authority,
      client_id: settings.clientId,
      redirect_uri: `${origin}/callback`,
      post_logout_redirect_uri: `${origin}/`,
      response_type: 'code',
      scope: settings.scope,
      // The sign-in or sign-up request saves its PKCE verifier here, and
      // /callback reads it back.
      stateStore: new WebStorageStateStore({ store }),
    };
    this.um = new UserManager({
      ...this.client,
      userStore: new WebStorageStateStore({ store }),
      // Renews with the refresh token a minute before the access token expires.
      automaticSilentRenew: true,
      // The ID token already has the email. Cognito's userinfo endpoint
      // would need another scope.
      loadUserInfo: false,
    });
    this.um.events.addUserLoaded((u) => this.setUser(u));
    this.um.events.addUserUnloaded(() => this.setUser(null));
  }

  getState = (): SessionState => this.state;

  subscribe = (listener: () => void): (() => void) => {
    this.listeners.add(listener);
    return () => { this.listeners.delete(listener); };
  };

  private setState(next: Partial<SessionState>) {
    this.state = { ...this.state, ...next };
    for (const l of this.listeners) l();
  }

  private setUser(user: User | null) {
    this.user = user && !user.expired ? user : null;
    this.setState({
      status: this.user ? 'signedIn' : 'signedOut',
      email: (this.user?.profile.email as string | undefined) ?? null,
      ...(this.user ? { message: null } : {}),
    });
  }

  async init() {
    let user = await this.um.getUser();
    if (user?.expired) {
      user = (user.refresh_token && await this.um.signinSilent().catch(() => null)) || null;
      if (!user) await this.um.removeUser();
    }
    // On /callback, completeSignIn may have signed the user in meanwhile.
    if (this.getState().status !== 'signedIn') this.setUser(user);
  }

  headers(): Record<string, string> {
    return this.user ? { Authorization: `Bearer ${this.user.access_token}` } : {};
  }

  renew(): Promise<boolean> {
    // Without a refresh token, signinSilent would try a hidden iframe, which
    // Cognito's pages refuse; there is nothing to renew.
    if (!this.user?.refresh_token) return Promise.resolve(false);
    // Several requests can be refused at once; renew once for all of them.
    this.renewing ??= this.um.signinSilent()
      .then((u) => { this.setUser(u); return !!u; })
      .catch(() => false)
      .finally(() => { this.renewing = null; });
    return this.renewing;
  }

  expire(reason: string) {
    void this.um.removeUser();
    this.user = null;
    this.setState({ status: 'signedOut', email: null, message: reason });
  }

  signIn(returnTo: string) {
    return this.redirect(returnTo, null);
  }

  signUp(returnTo: string) {
    // Cognito's /signup takes the authorization endpoint's parameters, PKCE
    // included. Once the new account's email is confirmed it sends the
    // browser to /callback with a code, as a sign-in does.
    return this.redirect(returnTo, this.settings.signupUrl);
  }

  /** Send the browser to the authorization endpoint, or to `page` with the
   *  same request. Either way /callback finishes it with the saved state. */
  private async redirect(returnTo: string, page: string | null) {
    const client = new OidcClient(page
      ? { ...this.client, metadataSeed: { authorization_endpoint: page } }
      : this.client);
    const request = await client.createSigninRequest({
      request_type: 'si:r',
      state: { returnTo: safeReturnTo(returnTo) },
    });
    this.navigate(request.url);
  }

  async completeSignIn(url?: string): Promise<string> {
    const user = await this.um.signinRedirectCallback(url);
    this.setUser(user);
    return safeReturnTo((user.state as { returnTo?: unknown } | undefined)?.returnTo);
  }

  async signOut() {
    const { logoutUrl, clientId } = this.settings;
    if (logoutUrl) {
      // Cognito: its /logout ends the session on its own pages too, then
      // sends the browser to logout_uri (one of the client's logout URLs).
      await this.um.removeUser();
      const url = new URL(logoutUrl);
      url.searchParams.set('client_id', clientId);
      url.searchParams.set('logout_uri', `${this.origin}/`);
      this.navigate(url.toString());
      return;
    }
    const end = await this.um.metadataService.getEndSessionEndpoint().catch(() => undefined);
    if (end) {
      await this.um.signoutRedirect();
      return;
    }
    await this.um.removeUser();
  }
}

/** The page signed in with an API key once (rocktalk/api/static/map.html, now
 *  gone); a key left in this origin's storage is only something to steal. */
export const OLD_API_KEY_STORE = 'rocktalk.api_key';

export class MissingLoginSettings extends Error {
  constructor() {
    super(`This build has no login settings: set ${REQUIRED_SETTINGS.join(' and ')} `
          + '(web/.env.example).');
    this.name = 'MissingLoginSettings';
  }
}

export function createSession(): Session {
  try { window.localStorage.removeItem(OLD_API_KEY_STORE); } catch { /* storage refused */ }
  const settings = oidcSettings();
  if (!settings) throw new MissingLoginSettings();
  return new OidcSession(settings);
}
