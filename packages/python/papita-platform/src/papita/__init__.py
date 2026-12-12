"""Papita platform framework.

Subpackages are imported explicitly (``from papita.web import create_app``);
importing ``papita`` itself never pulls optional dependencies.
"""

import importlib.metadata as _metadata

try:
    __version__ = _metadata.version("papita-platform")
except _metadata.PackageNotFoundError:  # pragma: no cover - running from a source checkout
    __version__ = "0.0.0+unknown"

__all__ = ["__version__"]
