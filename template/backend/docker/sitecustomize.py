"""Restrict TLS key exchange to classic X25519 on OpenSSL 3.5+ (container networking workaround).

OpenSSL 3.5 offers a hybrid post-quantum key share (X25519MLKEM768) by default. Some networks
drop the resulting large ClientHello, so TLS handshakes stall until they time out. Limiting the
group to X25519 keeps the ClientHello small and the key exchange classic.

Python imports this module at start-up because the image installs it into the venv's
``site-packages``. Set ``PAPITA_TLS_CLASSIC_GROUPS=0`` to disable it once your network passes
hybrid key shares.

It wraps ``ssl.SSLContext.__new__`` instead of replacing the ``ssl.SSLContext`` name: the stdlib's
property setters look that name up at call time, so swapping it causes recursion.
"""

from __future__ import annotations

import os
import ssl

_CLASSIC_GROUP = "X25519"
_MIN_OPENSSL_FOR_HYBRID_KEY_SHARE = (3, 5)


def _should_apply() -> bool:
    if os.environ.get("PAPITA_TLS_CLASSIC_GROUPS", "1").strip() == "0":
        return False
    return ssl.OPENSSL_VERSION_INFO[:2] >= _MIN_OPENSSL_FOR_HYBRID_KEY_SHARE


def _install() -> None:
    original_new = ssl.SSLContext.__new__

    def _classic_group_new(cls: type[ssl.SSLContext], *args: object, **kwargs: object) -> ssl.SSLContext:
        context = original_new(cls, *args, **kwargs)  # type: ignore[call-overload]
        context.set_ecdh_curve(_CLASSIC_GROUP)
        return context

    ssl.SSLContext.__new__ = staticmethod(_classic_group_new)  # type: ignore[method-assign,assignment]


if _should_apply():
    _install()
