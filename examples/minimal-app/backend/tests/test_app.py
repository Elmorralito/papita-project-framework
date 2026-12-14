from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from minimal_app import __version__
from minimal_app.__main__ import main
from minimal_app.presentation.app import build_app
from minimal_app.settings import AppSettings


def test_liveness_and_info(settings: AppSettings) -> None:
    client = TestClient(build_app(settings))  # no lifespan: the metrics port stays closed

    live = client.get("/health/live")
    assert live.status_code == 200
    assert live.headers["x-correlation-id"]

    info = client.get("/api/v1/info")
    assert info.status_code == 200
    assert info.json() == {"name": "minimal-app", "version": __version__}


def test_unknown_route_uses_the_error_envelope(settings: AppSettings) -> None:
    response = TestClient(build_app(settings)).get("/api/v1/missing")
    assert response.status_code == 404
    assert "error" in response.json()


@pytest.mark.parametrize("secret", ["", "short", "changeme" * 8])
def test_weak_session_secret_is_refused(settings: AppSettings, secret: str) -> None:
    with pytest.raises(ValidationError):
        AppSettings(**{**settings.model_dump(), "session_secret": secret})


def test_version_flag(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exit_info:
        main(["--version"])
    assert exit_info.value.code == 0
    assert __version__ in capsys.readouterr().out
