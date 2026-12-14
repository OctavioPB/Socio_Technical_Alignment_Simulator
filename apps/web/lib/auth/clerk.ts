/** True when a real Clerk publishable key is configured (else: dev passthrough). */
export const hasValidClerkKey = /^pk_(test|live)_[A-Za-z0-9+/]{30,}/.test(
  process.env.NEXT_PUBLIC_CLERK_PUBLISHABLE_KEY ?? "",
)
