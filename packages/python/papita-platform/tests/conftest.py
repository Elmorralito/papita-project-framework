from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def _isolate_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Never let a developer's PAPITA_* environment leak into tests."""
    import os

    for key in list(os.environ):
        if key.startswith("PAPITA_"):
            monkeypatch.delenv(key, raising=False)
