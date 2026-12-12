"""Domain errors. The presentation layer maps them to the API error envelope."""

from __future__ import annotations


class DomainError(Exception):
    """Base for errors raised by domain rules."""
