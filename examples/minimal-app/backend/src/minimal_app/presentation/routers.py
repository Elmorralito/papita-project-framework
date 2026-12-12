"""HTTP routes. Keep them thin: validate, call a use case, map the result."""

from __future__ import annotations

from fastapi import APIRouter
from pydantic import BaseModel

from minimal_app import __version__

router = APIRouter(prefix="/v1", tags=["meta"])


class ServiceInfo(BaseModel):
    """Public build information."""

    name: str
    version: str


@router.get("/info", response_model=ServiceInfo)
def info() -> ServiceInfo:
    """Name and version of the running build."""
    return ServiceInfo(name="minimal-app", version=__version__)
