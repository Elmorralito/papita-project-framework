# `papita.crypto`

Extra: `papita-platform[crypto]` (importing `papita.crypto` without it raises
`MissingExtraError`). A purpose-bound key ring for secrets at rest: Fernet keys
(AES-128-CBC + HMAC-SHA256) derived from configured secrets with HKDF-SHA256, where the
first secret encrypts and the rest only decrypt, so keys rotate without downtime.

## Use it for

- Encrypting values the app must read back later: provider refresh tokens, webhook
  signing secrets, third-party API keys stored per tenant.
- Short-lived sealed values that must also expire (`decrypt(..., ttl=...)`).
- Re-encrypting existing rows under a new key with `rotate()`.

## Quick start

```python
from papita.crypto import DecryptionError, KeyRing

ring = KeyRing.from_secrets(
    settings.refresh_token_key,  # primary (SecretStr): encrypts
    *settings.refresh_token_previous_keys,  # decrypt only
    info=b"acme:provider-refresh-token:v1",
)

row.refresh_token_enc = ring.encrypt(refresh_token)  # str -> ASCII token

try:
    refresh_token = ring.decrypt_text(row.refresh_token_enc)
except DecryptionError:
    raise ReconnectRequired() from None  # your PlatformError subclass

# rotation job, after the new key is primary
row.refresh_token_enc = ring.rotate(row.refresh_token_enc)
```

## Key APIs

| Name | Purpose |
|---|---|
| `KeyRing.from_secrets(primary, *previous, info, salt=None)` | Derive one Fernet key per secret for the purpose named by `info` (4-255 bytes) |
| `KeyRing(fernets)` | Ring from ready `Fernet` objects; the first encrypts |
| `encrypt(data)` | `bytes` or `str` (UTF-8) → URL-safe ASCII token, randomized per call |
| `decrypt(token, ttl=None)` / `decrypt_text(token, ttl=None)` | Plaintext as `bytes` / `str`; `ttl` (seconds or `timedelta`) rejects older tokens |
| `rotate(token)` | Re-encrypt under the primary key, keeping the original timestamp |
| `DecryptionError` | Generic failure: tampered, expired, malformed or another key; no cause attached |
| `keyring.MIN_SECRET_LENGTH` (32), `keyring.MAX_TOKEN_LENGTH` (1 MiB) | Limits enforced by `from_secrets` and `decrypt` |

## Invariants

- One `info` per purpose, versioned (`b"<app>:<purpose>:v1"`); never share a ring between
  purposes. Changing `info` or `salt` changes every key, so both stay fixed for the
  lifetime of the data.
- Secrets come from settings as `SecretStr` and pass `require_secret` (>= 32 chars, not a
  placeholder, all distinct). Never hard-code them or call `Fernet.generate_key()` at
  startup.
- Rotation, in order: deploy the new secret as a `previous` entry everywhere, promote it to
  `primary` with the old one as `previous`, run `rotate()` over every row, and remove the old
  secret only after no row still needs it.
- Treat `DecryptionError` as "unreadable": catch it at the use case and raise a domain
  error. It is not a `PlatformError`, so uncaught it becomes a 500.
- Never log plaintext, ciphertext, secrets or the ring's inputs; `repr(ring)` shows only
  the key count.

## Extension points

- `KeyRing(fernets)` for keys you obtain yourself (for example unwrapped from
  `<secret-store>`), still first-encrypts.
- `ttl=` on decrypt for values that must expire; `salt=` when a deployment-wide fixed salt
  is wanted.

## Verify

```bash
poetry run pytest -q tests/ -k "crypto or keyring"
# keep tests like: a ring with another `info` raises DecryptionError; a ring built
# from_secrets(new, old) decrypts old rows and rotate() makes them unreadable to old-only.
```

## Common mistakes

- Encrypting passwords; hash them with `Argon2PasswordHasher` instead.
- Looking rows up by ciphertext (it is randomized); store a separate digest for lookups.
- Dropping the old secret before the rotation job finished, which makes rows unreadable.
- Reusing one ring (one `info`) for unrelated secrets.
