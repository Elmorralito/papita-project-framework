# `papita.auth`

Extra: `papita-platform[auth]`. Purpose-scoped application tokens, OIDC ID-token
verification with PKCE, personal API tokens, Argon2id passwords and RBAC over live grants.
RBAC, `Principal` and `api_tokens` use only the standard library; `TokenService`, the OIDC
helpers and `Argon2PasswordHasher` raise `MissingExtraError` without the extra.

## Use it for

- Issuing and verifying the app's own JWTs, one key, audience and lifetime per purpose
  (`access`, `selection`, `refresh`, ...).
- Signing in through an external OIDC provider (authorization code + PKCE), then issuing
  your own tokens.
- Personal API tokens stored only as SHA-256 digests; Argon2id password hashes with
  rehash-on-login.
- "May this principal do X here?" over a tenant's scope tree, read from live grants.

## Quick start

```python
from datetime import timedelta
from papita.auth import (
    Argon2PasswordHasher,
    AuthMethod,
    Authorizer,
    KeySpec,
    PermissionCatalog,
    TokenService,
    api_tokens,
    new_session_id,
)
from papita.core.errors import UnauthorizedError

tokens = TokenService(
    {
        "access": KeySpec(
            issuer="https://api.example.com",
            audience="api.example.com/access",
            ttl=timedelta(minutes=15),
            secret=settings.access_token_secret,
        ),
        "selection": KeySpec(
            issuer="https://api.example.com",
            audience="api.example.com/selection",
            ttl=timedelta(minutes=5),
            secret=settings.selection_token_secret,
        ),
    }
)
hasher = Argon2PasswordHasher()

# login: always verify, even when the account does not exist
ok, new_hash = hasher.verify_and_update(body.password, user.password_hash if user else None)
if not ok:
    raise UnauthorizedError()
if new_hash:
    users.save_password_hash(user.id, new_hash)
issued = tokens.issue("access", user.id, claims={"tid": tenant_id, "sid": new_session_id()})

# per request: verify for one purpose, then hand only the Principal on
principal = tokens.verify("access", bearer).to_principal(auth_method=AuthMethod.PASSWORD)

authorizer = Authorizer(
    grant_repo,
    PermissionCatalog.for_resources(["items", "reports"]),
    scope_resolver,
    roles={"viewer": frozenset({"items:read"}), "editor": frozenset({"items:write", "reports:read"})},
)
authorizer.require(principal, "items:write", item.scope_id)  # ForbiddenError (403) otherwise

# personal API token: show plaintext once, persist prefix + hash
minted = api_tokens.generate("pat_")
token_repo.add(prefix=minted.prefix, token_hash=minted.token_hash)
```

OIDC login:

```python
from papita.auth import IdentityRejectedError, OidcProviderConfig, pkce_pair, random_state, states_match

provider = OidcProviderConfig.from_discovery(
    reviewed_discovery_document,
    client_id=settings.oidc_client_id,
    redirect_uri="https://app.example.com/auth/callback",
    expected_issuer="https://idp.example.com",
)
verifier = provider.id_token_verifier()
pkce, state, nonce = pkce_pair(), random_state(), random_state()
redirect_to = provider.authorization_url(state=state, code_challenge=pkce.challenge, nonce=nonce)

# callback (after your own code-for-token exchange using pkce.verifier)
if not states_match(login.state, query_state):
    raise IdentityRejectedError("state")
identity = verifier.verify(id_token, nonce=login.nonce)  # then issue your own tokens
```

## Key APIs

| Name | Purpose |
|---|---|
| `KeySpec(issuer, audience, ttl, algorithm="HS256", secret, private_key, public_key, previous_secrets, previous_public_keys)` | One purpose's signing config. HS256 secret >= 32 chars; RS256 >= 2048 bits; ES256 on P-256 |
| `TokenService(keys, *, leeway=timedelta(0), clock=None)` | `issue(purpose, subject, *, claims, ttl, not_after)` → `IssuedToken`; `verify(purpose, token)` → `VerifiedToken` |
| `VerifiedToken.to_principal(*, auth_method, tenant_claim="tid", session_claim="sid", email_claim="email", scopes_claim=None)` | Build the `Principal`; role claims are ignored |
| `Principal(subject, tenant_id, session_id, auth_method, scopes=None, email=None)`, `AuthMethod`, `new_session_id()` | The caller route code sees; `scopes` only narrows |
| `PermissionCatalog(permissions, *, implies)` / `.for_resources(resources, *, actions=("read","write"), extra, implies)` | Closed `<resource>:<action>` set; `write` implies `read` |
| `Authorizer(grants, catalog, resolver, roles, tenant_wide_roles=frozenset())` | `can` / `require(principal, permission, scope_id=None)`; `access()` → `ScopeAccess` for list filters |
| `Grant(principal_id, role, scope_id=None)`, `GrantRepository`, `ScopeResolver` | Ports you implement: `live_grants(principal_id, tenant_id)`, `ancestors(tenant_id, scope_id)` |
| `OidcProviderConfig(...)` / `.from_discovery(document, *, client_id, redirect_uri, expected_issuer, scopes)` | `expected_issuer` is required and must equal the document's `issuer`; `algorithms` must be asymmetric and `issuer` has no query or fragment. `authorization_url(*, state, code_challenge, nonce, extra_params)`, `id_token_verifier(**kwargs)` |
| `OidcIdTokenVerifier(issuer, audience, jwks_url, *, algorithms=("RS256",), require_email_verified=True, leeway=30, expected_claims, ...)` | `verify(id_token, *, nonce=None)` → `OidcIdentity`; a `sub` with surrounding whitespace is rejected, never trimmed |
| `pkce_pair()`, `pkce_challenge(verifier)`, `random_state(nbytes=32)`, `states_match(expected, presented)` | PKCE S256 and constant-time `state` checks |
| `api_tokens.generate(prefix)`, `.verify(presented, stored_hash)`, `.looks_like_token`, `.visible_prefix`, `.hash_token` | `<prefix><random>` tokens (the prefix ends in `_`, for example `pat_`); constant-time verify with a dummy digest |
| `Argon2PasswordHasher(*, time_cost, memory_cost, parallelism, hash_len, salt_len, allow_weak=False)` | `hash`, `verify(password, password_hash_or_None)`, `verify_and_update`, `needs_rehash`. Floors: `time_cost>=2`, `memory_cost>=19456` KiB, `hash_len>=16`, `salt_len>=16`; `allow_weak=True` is for test suites only |
| `InvalidTokenError(reason)`, `TokenExpiredError`, `IdentityRejectedError(reason)`, `UnknownPermissionError` | 401 errors with generic messages; `reason` is for server logs only |

## Invariants

- One `KeySpec` per purpose with its own audience and key (the service refuses shared
  ones). Verify with the purpose the token was issued for; a `selection` ticket is never
  accepted as `access`.
- Authorization goes through `Authorizer`, which reads live grants on every check so a
  revocation applies on the next request. Never read roles from token claims or cache
  grants; credential `scopes` only narrow what grants allow.
- `ScopeResolver.ancestors` must raise for a node outside the tenant; checks on scoped
  resources pass the resource's `scope_id`, which is resolved even for tenant-root grants
  and `tenant_wide_roles`, so a foreign node raises instead of being allowed. Principals
  without a tenant and grants with an undefined role are denied.
- Token rotation, in order: deploy the new key as `previous_*` everywhere, promote it to
  `secret` / `private_key` with the old one in `previous_*`, then drop the old key once the
  purpose's `ttl` has passed. Verify-only services learn a new public key before the signer
  uses it.
- Provider ID tokens are never app sessions: pass the stored `nonce`, keep
  `require_email_verified=True` when email drives account linking, then issue your own
  tokens. ID tokens are asymmetric only; `HS*` and `none` are rejected.
- Never log or return tokens, API-token plaintext, passwords or `reason` codes. Compare
  secrets only through `api_tokens.verify`, `states_match` and the verifiers (all
  constant-time), and call `hasher.verify(password, None)` for unknown accounts (empty,
  disabled or non-Argon2 stored hashes get the same dummy verification).
- Never pass `allow_weak=True` to `Argon2PasswordHasher` outside tests; hashes made with
  weak parameters are flagged by `needs_rehash` on the production hasher.

## Extension points

- `GrantRepository` and `ScopeResolver` protocols (database-backed in your infrastructure
  layer); `PermissionCatalog(implies=...)` and `tenant_wide_roles` for role design.
- `TokenService(clock=...)` and `OidcIdTokenVerifier(jwks_client=...)` for tests; the
  injected clock drives both `issue` and `verify` (`exp`/`nbf`/`iat` with the configured
  `leeway`). Any object with `get_signing_key_from_jwt(token)` works as a JWKS client.
- `Argon2PasswordHasher(time_cost=1, memory_cost=8, parallelism=1, allow_weak=True)` for
  fast test suites.
- `issue(..., not_after=...)` caps a token at a server-side session's absolute expiry.
- The authorization-code exchange against `token_endpoint` is your own HTTP call; only
  the resulting ID token goes through the verifier.

## Verify

```bash
poetry run pytest -q tests/ -k "auth or token or rbac"
# keep tests like: selection ticket rejected by tokens.verify("access", ...),
# revoked grant denied on the next authorizer.can(...), unknown account still hashes.
```

## Common mistakes

- `if user is None: raise ...` before hashing; it leaks which accounts exist.
- `presented == stored` for tokens or `state`; use the constant-time helpers.
- Calling `authorizer.can(principal, perm)` without `scope_id` for a scoped resource
  (that asks about the whole tenant and denies scoped grants).
- Using `new_session_id()` as the `sid` when sessions live in `RedisSessionStore`; that
  store mints its own id from `create()`.
