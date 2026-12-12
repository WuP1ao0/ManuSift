"""Minimal stdlib retry & HTTP error classification for optional network detectors.

Replaces legacy `manusift.retry` + `tenacity` so `manusift-core` stays lightweight and zero-bloat.
"""
from __future__ import annotations

import functools
import time
from typing import Any, Callable, TypeVar

try:
    import httpx as _httpx

    _RETRYABLE_TRANSPORT_ERRORS: tuple[type[BaseException], ...] = (
        TimeoutError,
        ConnectionError,
        OSError,
        _httpx.TransportError,
    )
except ImportError:  # pragma: no cover
    _RETRYABLE_TRANSPORT_ERRORS = (TimeoutError, ConnectionError, OSError)

T = TypeVar("T")


class RemoteServiceError(Exception):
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
    if 500 <= status < 600:
        return ServerError_
    if status == 429:
        return RateLimited
    if status in (401, 403):
        return AuthError
    if 400 <= status < 500:
        return BadRequest
    return RemoteServiceError


def remote_call(
    breaker_name: str,
    *,
    max_attempts: int = 3,
    multiplier: float = 0.5,
    max_wait: float = 4.0,
) -> Callable[[Callable[..., T]], Callable[..., T]]:
    """Lightweight exponential backoff decorator for optional external API checks."""

    def decorator(fn: Callable[..., T]) -> Callable[..., T]:
        @functools.wraps(fn)
        def wrapper(*args: Any, **kwargs: Any) -> T:
            last_exc: BaseException | None = None
            for attempt in range(1, max(1, max_attempts) + 1):
                try:
                    return fn(*args, **kwargs)
                except RemoteServiceError as exc:
                    last_exc = exc
                    if not exc.retryable or attempt >= max_attempts:
                        raise
                    time.sleep(min(max_wait, multiplier * (2 ** (attempt - 1))))
                except _RETRYABLE_TRANSPORT_ERRORS as exc:
                    last_exc = exc
                    if attempt >= max_attempts:
                        raise
                    time.sleep(min(max_wait, multiplier * (2 ** (attempt - 1))))
            assert last_exc is not None
            raise last_exc

        return wrapper

    return decorator
