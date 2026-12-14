"""Container entrypoint: ``minimal-app api`` | ``--version``."""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence

from minimal_app import __version__


def _api() -> int:
    """Serve the API with uvicorn until the process is stopped."""
    import uvicorn  # noqa: PLC0415 - only the API command needs the server

    from minimal_app.settings import get_settings  # noqa: PLC0415

    settings = get_settings()
    uvicorn.run(
        "minimal_app.presentation.app:build_app",
        factory=True,
        host=settings.host,
        port=settings.port,
        proxy_headers=False,  # the platform middleware resolves client IPs from trusted proxies only
        server_header=False,
        access_log=False,  # requests are logged by the platform middleware with redaction
        log_config=None,
    )
    return 0


COMMANDS = {
    "api": _api,
}


def main(argv: Sequence[str] | None = None) -> int:
    """Run one command and return its exit status."""
    parser = argparse.ArgumentParser(prog="minimal-app")
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument("command", choices=sorted(COMMANDS))
    args = parser.parse_args(argv)
    return COMMANDS[args.command]()


if __name__ == "__main__":
    sys.exit(main())
