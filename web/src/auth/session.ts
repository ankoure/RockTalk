// Who is signed in, and the credentials the API calls send.
//
// With login settings (config.ts) the app signs people in with OpenID Connect:
// the authorization code flow with PKCE, through the identity provider's own
// pages (Cognito's managed login, #188), and sends the access token as
// `Authorization: Bearer`. Without them it takes an API key and sends it as
// X-API-Key, as the old /map page did; that is for development.
//
// Tokens are kept in localStorage so a new tab or a restart stays signed in.
// The access token lasts an hour and is renewed with the refresh token
// (30 days with Cognito) before it expires.

import { UserManager, WebStorageStateStore, type User } from 'oidc-client-ts';

import type { Credentials } from '../api/client';
import { oidcSettings, type OidcSettings } from '../config';

export type SessionStatus = 'loading' | 'signedOut' | 'signedIn';

export interface SessionState {
  status: SessionStatus;
  email: string | null;
  /** Why the last session ended, for the sign-in page. */
  message: string | null;
}

export interface Session extends Credentials {
  readonly mode: 'oidc' | 'apiKey';
  getState(): SessionState;
  subscribe(listener: () => void): () => void;
  /** Restore a saved session. */
  init(): Promise<void>;
  /** Go to the identity provider's sign-in page (OIDC only). */
  signIn(returnTo: string): Promise<void>;
  /** Use this API key (API-key mode only). */
  signInWithKey(key: string): void;
  /** Finish signing in on /callback; the path to go back to. */
  completeSignIn(): Promise<string>;
  signOut(): Promise<void>;
}

/** Only a path on this site: an open redirect otherwise. */
export function safeReturnTo(path: unknown, fallback = '/explore'): string {
  return typeof path === 'string' && path.startsWith('/') && !path.startsWith('//')
    && !path.startsWith('/\\') ? path : fallback;
}

abstract class BaseSession {
  private state: SessionState = { status: 'loading', email: null, message: null };
  private listeners = new Set<() => void>();

  getState = (): SessionState => this.state;

  subscribe = (listener: () => void): (() => void) => {
    this.listeners.add(listener);
    return () => { this.listeners.delete(listener); };
  };

  protected setState(next: Partial<SessionState>) {
    this.state = { ...this.state, ...next };
    for (const l of this.listeners) l();
  }
}

export class OidcSession extends BaseSession implements Session {
  readonly mode = 'oidc' as const;
  private readonly um: UserManager;
  private user: User | null = null;
  private renewing: Promise<boolean> | null = null;
  private readonly settings: OidcSettings;
  private readonly origin: string;

  constructor(settings: OidcSettings, origin = window.location.origin,
              store: Storage = window.localStorage) {
    super();
    this.settings = settings;
    this.origin = origin;
    this.um = new UserManager({
      authority: settings.authority,
      client_id: settings.clientId,
      redirect_uri: `${origin}/callback`,
      post_logout_redirect_uri: `${origin}/`,
      response_type: 'code',
      scope: settings.scope,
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

  async signIn(returnTo: string) {
    await this.um.signinRedirect({ state: { returnTo: safeReturnTo(returnTo) } });
  }

  signInWithKey(): void {
    throw new Error('this build signs in through the identity provider');
  }

  async completeSignIn(): Promise<string> {
    const user = await this.um.signinRedirectCallback();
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
      window.location.assign(url.toString());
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

// The same localStorage entry the old /map page used, so a saved key carries over.
export const API_KEY_STORE = 'rocktalk.api_key';

export class ApiKeySession extends BaseSession implements Session {
  readonly mode = 'apiKey' as const;
  private key: string | null = null;
  private readonly store: Storage;

  constructor(store: Storage = window.localStorage) {
    super();
    this.store = store;
  }

  async init() {
    try { this.key = this.store.getItem(API_KEY_STORE); } catch { this.key = null; }
    this.setState({ status: this.key ? 'signedIn' : 'signedOut' });
  }

  headers(): Record<string, string> {
    return this.key ? { 'X-API-Key': this.key } : {};
  }

  renew() { return Promise.resolve(false); }

  expire(reason: string) {
    this.forget();
    this.setState({ status: 'signedOut', message: reason });
  }

  async signIn() {
    throw new Error('this build signs in with an API key');
  }

  signInWithKey(key: string) {
    this.key = key.trim() || null;
    try {
      if (this.key) this.store.setItem(API_KEY_STORE, this.key);
      else this.store.removeItem(API_KEY_STORE);
    } catch {
      // storage refused (private mode): the key lasts until the tab closes
    }
    this.setState({ status: this.key ? 'signedIn' : 'signedOut', message: null });
  }

  async completeSignIn() { return '/explore'; }

  async signOut() {
    this.forget();
    this.setState({ status: 'signedOut', message: null });
  }

  private forget() {
    this.key = null;
    try { this.store.removeItem(API_KEY_STORE); } catch { /* nothing saved */ }
  }
}

export function createSession(): Session {
  const settings = oidcSettings();
  return settings ? new OidcSession(settings) : new ApiKeySession();
}
