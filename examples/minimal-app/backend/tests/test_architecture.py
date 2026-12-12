from __future__ import annotations

from pathlib import Path

from papita.testing.architecture import assert_layer_imports


def test_layers_depend_inward_only() -> None:
    assert_layer_imports(Path(__file__).parents[1] / "src" / "minimal_app", "minimal_app")
