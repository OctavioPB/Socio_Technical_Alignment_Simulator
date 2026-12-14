/**
 * Server-side fetch that forwards the signed-in user's Clerk token to the STAS API
 * (ADR-005). Same signature as `fetch`; use from Server Components only.
 *
 * Calling Clerk's `auth()` makes the page dynamic, so per-user API responses are
 * never shared through Next's data cache. In dev passthrough mode (no valid
 * Clerk key) no header is added.
 */

import { auth } from "@clerk/nextjs/server"
import { hasValidClerkKey } from "@/lib/auth/clerk"

export async function serverFetch(input: string, init: RequestInit = {}): Promise<Response> {
  const headers = new Headers(init.headers)
  if (hasValidClerkKey && !headers.has("Authorization")) {
    const token = await auth().getToken()
    if (token) headers.set("Authorization", `Bearer ${token}`)
  }
  return fetch(input, { ...init, headers })
}
