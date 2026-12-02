from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any

RawLead = dict[str, Any]


class SourceError(RuntimeError):
    pass


class Source(ABC):
    name: str = "base"
    pro_only: bool = False
    # Fail-soft sources swallow their own errors so one flaky endpoint never
    # kills a sourcing job; they record the reason here so the worker can
    # explain a zero-lead run instead of showing a silent "Done, 0 leads".
    last_error: str | None = None

    def _record_error(self, exc: BaseException) -> None:
        message = str(exc).strip()
        self.last_error = (
            f"{type(exc).__name__}: {message}" if message else type(exc).__name__
        )

    @abstractmethod
    async def search(self, filters: dict, limit: int, client=None) -> list[RawLead]:
        ...
