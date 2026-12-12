"""Unit of work: one transaction per use case."""

from __future__ import annotations

from types import TracebackType
from typing import Literal, Self

from sqlalchemy.orm import Session


class UnitOfWork:
    """Commits on success, rolls back on error.

    ``mode="flush"`` only flushes, for callers that own the outer transaction (tests,
    idempotency wrappers that must commit the stored response together with the write).
    """

    def __init__(self, session: Session, *, mode: Literal["commit", "flush"] = "commit") -> None:
        self.session = session
        self.mode = mode

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        if exc_type is not None:
            self.session.rollback()
            return
        if self.mode == "commit":
            self.session.commit()
        else:
            self.session.flush()
