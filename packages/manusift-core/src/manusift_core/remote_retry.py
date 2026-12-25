"""Pure-stdlib retry and HTTP error classification helpers for optional network clients."""

from __future__ import annotations

import functools
import time
from collections.abc import Callable
from typing import Any, TypeVar

T = TypeVar("T")

_STDLIB_TRANSPORT_ERRORS: tuple[type[BaseException], ...] = (
    TimeoutError,
    ConnectionError,
    OSError,
)


class RemoteServiceError(Exception):
    """Base error raised by remote registry/HTTP clients."""

    retryable: bool = False


class ServerError_(RemoteServiceError):
    retryable = True


class RateLimited(RemoteServiceError):
    retryable = True


class AuthError(RemoteServiceError):
    retryable = False


class BadRequest(RemoteServiceError):
    retryable = False


def classify_status(status: int) -> type[RemoteServiceError]:
    """Map an HTTP status code to a retryable or fatal :class:`RemoteServiceError`."""
    if 500 <= status < 600:
        return ServerError_
    if status == 429:
        return RateLimited
    if status in (401, 403):
        return AuthError
    if 400 <= status < 500:
        return BadRequest
    return RemoteServiceError


def _is_retryable_transport_error(exc: BaseException) -> bool:
    if isinstance(exc, _STDLIB_TRANSPORT_ERRORS):
        return True
    # Avoid eager httpx import while still treating httpx.TransportError as retryable.
    for cls in type(exc).__mro__:
        if cls.__module__.startswith("httpx") and cls.__name__ == "TransportError":
            return True
    return False


def remote_call(
    breaker_name: str,
    *,
    max_attempts: int = 3,
    multiplier: float = 0.5,
    max_wait: float = 4.0,
) -> Callable[[Callable[..., T]], Callable[..., T]]:
    """Lightweight exponential backoff decorator for optional external API checks."""
    _ = breaker_name

    def decorator(fn: Callable[..., T]) -> Callable[..., T]:
        @functools.wraps(fn)
        def wrapper(*args: Any, **kwargs: Any) -> T:
            last_exc: BaseException | None = None
            attempts = max(1, int(max_attempts))
            for attempt in range(1, attempts + 1):
                try:
                    return fn(*args, **kwargs)
                except RemoteServiceError as exc:
                    last_exc = exc
                    if not exc.retryable or attempt >= attempts:
                        raise
                    time.sleep(min(max_wait, multiplier * (2 ** (attempt - 1))))
                except BaseException as exc:
                    if not _is_retryable_transport_error(exc):
                        raise
                    last_exc = exc
                    if attempt >= attempts:
                        raise
                    time.sleep(min(max_wait, multiplier * (2 ** (attempt - 1))))
            assert last_exc is not None
            raise last_exc

        return wrapper

    return decorator


__all__ = [
    "AuthError",
    "BadRequest",
    "RateLimited",
    "RemoteServiceError",
    "ServerError_",
    "classify_status",
    "remote_call",
]
