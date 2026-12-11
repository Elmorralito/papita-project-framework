# ADR-0007: Authentication and sessions

**Status:** Accepted

## Decision

- **Identity:** an `IdentityProvider` port. OIDC is the general case (JWKS, issuer, audience, `email_verified`, PKCE with S256). Cognito and Google are configuration presets for it. Password login with Argon2 and MFA is an optional adapter.
- **Owned tokens:** the app issues short-lived tokens through `TokenService`. Each purpose gets its own key, `aud`, TTL and algorithm from an allowlist. Required claims are `iss`, `aud`, `sub`, `exp`, `iat` and `jti`. A token for one purpose can never be verified as another.
- **Sessions:** stored server-side in Redis, with a sliding idle timeout, an absolute cap, a cap on concurrent sessions, and revocation that **fails closed**. Every request rechecks that the principal is still active.
- **Authorization:** grants are read live from the database. JWT role claims are informational only.
- **Browser:**
  - With `next-bff`, the session token sits in a `__Host-` httpOnly, Secure, SameSite=Strict cookie that only the BFF reads.
  - With `vite-spa`, the API sets an httpOnly cookie with `Path=/api`, and the backend CSRF middleware is mandatory.
- **API tokens:** personal API tokens use a prefix and are stored as hashes. They are an optional feature.
