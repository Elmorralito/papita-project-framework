"""Errors raised by the background-job helpers."""

from __future__ import annotations

from papita.core.errors import ValidationFailedError


class InvalidJobInputError(ValidationFailedError, ValueError):
    """Job input is invalid; retrying cannot help, so orchestrators must not retry it.

    Also a :class:`ValueError`, so it can be raised from pydantic validators.
    """

    code = "INVALID_JOB_INPUT"
    default_message = "The job input is invalid."
