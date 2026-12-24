/**
 * Browser authentication: OIDC Authorization Code flow with PKCE.
 *
 * - Public client: no client secret ever reaches the browser.
 * - Tokens are held in memory only (never localStorage/sessionStorage/cookies),
 *   so an injected script cannot read them back from storage after a reload.
 * - The access token is sent as a Bearer header; no cookies are used, so there
 *   is no CSRF surface.
 * - NEXT_PUBLIC_AUTH_DISABLED=true is for local development only; the API
 *   independently refuses to run without auth outside APP_ENV=development.
 */
import { InMemoryWebStorage, User, UserManager, WebStorageStateStore } from "oidc-client-ts";

export const authDisabled = process.env.NEXT_PUBLIC_AUTH_DISABLED === "true";

let manager: UserManager | null = null;
let currentUser: User | null = null;
let renewFailed = false;
let signInPromise: Promise<boolean> | null = null;

function getManager(): UserManager {
  if (manager) return manager;
  const authority = process.env.NEXT_PUBLIC_OIDC_AUTHORITY;
  const clientId = process.env.NEXT_PUBLIC_OIDC_CLIENT_ID;
  if (!authority || !clientId) {
    throw new Error("Sign-in is not configured (NEXT_PUBLIC_OIDC_AUTHORITY / NEXT_PUBLIC_OIDC_CLIENT_ID).");
  }
  manager = new UserManager({
    authority,
    client_id: clientId,
    redirect_uri: `${window.location.origin}/`,
    post_logout_redirect_uri: `${window.location.origin}/`,
    response_type: "code",
    scope: process.env.NEXT_PUBLIC_OIDC_SCOPE || "openid profile email",
    automaticSilentRenew: true,
    userStore: new WebStorageStateStore({ store: new InMemoryWebStorage() }),
    // The PKCE verifier/state must survive the redirect round-trip, so it lives
    // in sessionStorage briefly; it is single-use and removed on callback.
    stateStore: new WebStorageStateStore({ store: window.sessionStorage })
  });
  manager.events.addUserLoaded((u) => {
    currentUser = u;
    renewFailed = false;
  });
  manager.events.addUserSignedOut(() => {
    currentUser = null;
  });
  // A renewal that failed leaves the session as it is: it still holds until its own end, and
  // SessionNotice says so.
  manager.events.addSilentRenewError(() => {
    renewFailed = true;
  });
  return manager;
}

/** Resolves true once a valid session exists; otherwise redirects to the IdP. */
export function ensureSignedIn(): Promise<boolean> {
  if (authDisabled || typeof window === "undefined") return Promise.resolve(true);
  if (currentUser && !currentUser.expired) return Promise.resolve(true);
  if (signInPromise) return signInPromise;
  signInPromise = (async () => {
    const mgr = getManager();
    const params = new URLSearchParams(window.location.search);
    if (params.has("state") && (params.has("code") || params.has("error"))) {
      let returnTo = "/";
      try {
        // Throws when the provider refused ("access_denied") or the code cannot be used: the
        // caller shows the message. Ignoring a refusal sent the page back in an endless loop (B17-17).
        currentUser = await mgr.signinRedirectCallback();
        if (typeof currentUser.state === "string" && currentUser.state.startsWith("/")) returnTo = currentUser.state;
      } finally {
        // Remove the one-time answer from the address bar and history, also when it failed, or
        // every reload would fail on the same used code (B17-18).
        window.history.replaceState({}, document.title, returnTo);
      }
    }
    if (!currentUser || currentUser.expired) {
      const here = window.location.pathname + window.location.search + window.location.hash;
      await mgr.signinRedirect({ state: here.startsWith("/") && !here.startsWith("//") ? here : "/" });
      return false;
    }
    return true;
  })().finally(() => {
    signInPromise = null;
  });
  return signInPromise;
}

export function accessToken(): string | null {
  if (authDisabled) return null;
  return currentUser && !currentUser.expired ? currentUser.access_token : null;
}

/** Seconds until the sign-in ends (0 or less: ended); null when there is none, or when it renews
 * by itself (the provider gave a refresh token and no renewal has failed). */
export function sessionSecondsLeft(): number | null {
  if (authDisabled || !currentUser || (currentUser.refresh_token && !renewFailed)) return null;
  return currentUser.expires_in ?? null;
}

/** To the sign-in page and back to this one. */
export async function signInAgain(): Promise<void> {
  currentUser = null;
  await ensureSignedIn();
}

const REFUSED_KEY = "cap.auth.refused";
let refusedHere = false;       // the mark was set by this page load

/**
 * The API refused the token (401). True: sign in once more. False: a token from a sign-in just
 * made for this reason was refused too, so another one cannot help; the caller shows the error
 * (it sent the page to the sign-in page and back without end).
 */
export function tokenRefused(): boolean {
  try {
    if (window.sessionStorage.getItem(REFUSED_KEY) && !refusedHere) return false;
    window.sessionStorage.setItem(REFUSED_KEY, "1");
    refusedHere = true;
  } catch {
    /* storage disabled */
  }
  currentUser = null;
  return true;
}

/** The API accepted the token: a later 401 may sign in again. */
export function tokenAccepted(): void {
  try {
    if (window.sessionStorage.getItem(REFUSED_KEY)) window.sessionStorage.removeItem(REFUSED_KEY);
  } catch {
    /* storage disabled */
  }
}

export async function signOut(): Promise<void> {
  currentUser = null;
  if (authDisabled) {
    window.location.href = "/";
    return;
  }
  await getManager().signoutRedirect();
}
