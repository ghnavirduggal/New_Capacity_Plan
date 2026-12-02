/**
 * Browser authentication: OIDC Authorization Code flow with PKCE.
 *
 * - Public client: no client secret ever reaches the browser.
 * - Tokens are kept in memory only (not localStorage/sessionStorage), so an
 *   XSS payload can't read them back from storage after a reload.
 * - Silent renew keeps the short-lived access token fresh.
 */
import { InMemoryWebStorage, User, UserManager, WebStorageStateStore } from 'oidc-client-ts'

const env = import.meta.env
export const authDisabled = env.VITE_AUTH_DISABLED === 'true'

let manager: UserManager | null = null
let currentUser: User | null = null

function getManager(): UserManager {
  if (!manager) {
    if (!env.VITE_OIDC_AUTHORITY || !env.VITE_OIDC_CLIENT_ID) {
      throw new Error('OIDC is not configured (VITE_OIDC_AUTHORITY / VITE_OIDC_CLIENT_ID)')
    }
    manager = new UserManager({
      authority: env.VITE_OIDC_AUTHORITY,
      client_id: env.VITE_OIDC_CLIENT_ID,
      redirect_uri: `${window.location.origin}/`,
      post_logout_redirect_uri: `${window.location.origin}/`,
      response_type: 'code', // PKCE is applied automatically
      scope: env.VITE_OIDC_SCOPE ?? 'openid profile',
      automaticSilentRenew: true,
      userStore: new WebStorageStateStore({ store: new InMemoryWebStorage() }),
    })
    manager.events.addUserLoaded((u) => {
      currentUser = u
    })
    manager.events.addUserSignedOut(() => {
      currentUser = null
    })
  }
  return manager
}

/** Completes a redirect callback if present, otherwise starts sign-in. */
export async function ensureSignedIn(): Promise<string | null> {
  if (authDisabled) return 'local-dev'
  const mgr = getManager()
  const params = new URLSearchParams(window.location.search)
  if (params.has('code') && params.has('state')) {
    currentUser = await mgr.signinRedirectCallback()
    // Strip the one-time code from the address bar and history.
    window.history.replaceState({}, document.title, window.location.pathname)
  }
  if (!currentUser || currentUser.expired) {
    await mgr.signinRedirect()
    return null // navigating away
  }
  return currentUser.profile.name ?? currentUser.profile.sub
}

export function accessToken(): string | null {
  if (authDisabled) return null
  return currentUser && !currentUser.expired ? currentUser.access_token : null
}

export async function signOut(): Promise<void> {
  if (authDisabled) return
  await getManager().signoutRedirect()
}
