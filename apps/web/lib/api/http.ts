/**
 * Browser-side fetch that forwards the Clerk session token to the STAS API (ADR-005).
 *
 * Same signature as `fetch`. With Clerk configured, it adds
 * `Authorization: Bearer <session token>`. In dev passthrough mode (no valid
 * publishable key) it adds nothing and the API runs its dev auth bypass.
 *
 * Use from Client Components and hooks only. Server Components use
 * `serverFetch` from `./http-server`.
 */

import { hasValidClerkKey } from "@/lib/auth/clerk"

interface ClerkLike {
  loaded?: boolean
  session?: { getToken: () => Promise<string | null> } | null
}

const CLERK_LOAD_TIMEOUT_MS = 5_000

/** Clerk's browser SDK loads asynchronously; wait briefly so early fetches carry a token. */
async function clerkInstance(): Promise<ClerkLike | undefined> {
  const started = Date.now()
  for (;;) {
    const clerk = (window as unknown as { Clerk?: ClerkLike }).Clerk
    if (clerk?.loaded) return clerk
    if (Date.now() - started > CLERK_LOAD_TIMEOUT_MS) return clerk
    await new Promise((resolve) => setTimeout(resolve, 50))
  }
}

export async function sessionToken(): Promise<string | null> {
  if (!hasValidClerkKey || typeof window === "undefined") return null
  const clerk = await clerkInstance()
  return (await clerk?.session?.getToken()) ?? null
}

export async function authFetch(input: string, init: RequestInit = {}): Promise<Response> {
  const headers = new Headers(init.headers)
  if (!headers.has("Authorization")) {
    const token = await sessionToken()
    if (token) headers.set("Authorization", `Bearer ${token}`)
  }
  return fetch(input, { ...init, headers })
}
