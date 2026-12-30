"""Small async resilience primitives for external service boundaries."""

from __future__ import annotations

import asyncio
import errno
import socket
import random
import re
from collections.abc import Awaitable, Callable
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from enum import StrEnum
from math import isfinite
from time import monotonic
from urllib.error import HTTPError, URLError
from typing import TypeVar

import httpx
import httpx2
from anyio import CancelScope

T = TypeVar("T")


class CircuitState(StrEnum):
    CLOSED = "closed"
    OPEN = "open"
    HALF_OPEN = "half_open"


class CircuitOpenError(RuntimeError):
    """Raised when an operation is rejected by an open circuit."""


class AsyncCircuitBreaker:
    """In-process CLOSED/OPEN/HALF_OPEN circuit breaker.

    This protects one application process. A distributed deployment should put
    the same state contract in a shared store rather than claiming this local
    breaker coordinates every worker.
    """

    def __init__(
        self,
        *,
        failure_threshold: int = 3,
        recovery_timeout_seconds: float = 20.0,
        clock: Callable[[], float] = monotonic,
    ) -> None:
        if failure_threshold < 1:
            raise ValueError("failure_threshold must be at least 1")
        if recovery_timeout_seconds <= 0:
            raise ValueError("recovery_timeout_seconds must be greater than 0")
        self.failure_threshold = failure_threshold
        self.recovery_timeout_seconds = recovery_timeout_seconds
        self._clock = clock
        self._state = CircuitState.CLOSED
        self._failure_count = 0
        self._opened_at: float | None = None
        self._half_open_probe_running = False
        self._lock = asyncio.Lock()
        self._generation = 0

    @property
    def state(self) -> CircuitState:
        return self._state

    @property
    def failure_count(self) -> int:
        return self._failure_count

    async def call(
        self,
        operation: Callable[[], Awaitable[T]],
        *,
        should_record_failure: Callable[[Exception], bool] | None = None,
    ) -> T:
        generation = await self._before_call()
        try:
            result = await operation()
        except asyncio.CancelledError:
            with CancelScope(shield=True):
                await self._release_ignored_failure(generation)
            raise
        except Exception as exc:
            if should_record_failure is None or should_record_failure(exc):
                await self._record_failure(generation)
            else:
                await self._release_ignored_failure(generation)
            raise
        await self._record_success(generation)
        return result

    async def _before_call(self) -> int:
        async with self._lock:
            if self._state == CircuitState.OPEN:
                assert self._opened_at is not None
                if self._clock() - self._opened_at < self.recovery_timeout_seconds:
                    raise CircuitOpenError("The dependency circuit is open.")
                self._state = CircuitState.HALF_OPEN
            if self._state == CircuitState.HALF_OPEN:
                if self._half_open_probe_running:
                    raise CircuitOpenError("A half-open probe is already running.")
                self._half_open_probe_running = True
            return self._generation

    async def _record_success(self, generation: int) -> None:
        async with self._lock:
            if generation != self._generation:
                return
            self._state = CircuitState.CLOSED
            self._failure_count = 0
            self._opened_at = None
            self._half_open_probe_running = False

    async def _record_failure(self, generation: int) -> None:
        async with self._lock:
            if generation != self._generation:
                return
            self._failure_count += 1
            was_half_open = self._state == CircuitState.HALF_OPEN
            self._half_open_probe_running = False
            if was_half_open or self._failure_count >= self.failure_threshold:
                self._state = CircuitState.OPEN
                self._generation += 1
                self._opened_at = self._clock()

    async def _release_ignored_failure(self, generation: int) -> None:
        async with self._lock:
            if generation != self._generation:
                return
            self._half_open_probe_running = False


async def retry_async(
    operation: Callable[[], Awaitable[T]],
    *,
    attempts: int,
    base_delay_seconds: float = 0.05,
    max_delay_seconds: float = 2.0,
    remaining_seconds: Callable[[], float] | None = None,
    should_retry: Callable[[Exception], bool] | None = None,
    on_retry: Callable[[Exception, int, float], None] | None = None,
    random_value: Callable[[], float] = random.random,
) -> T:
    """Retry a transient async operation a finite number of times."""

    if attempts < 1:
        raise ValueError("attempts must be at least 1")
    if not all(
        isfinite(delay) and delay >= 0
        for delay in (base_delay_seconds, max_delay_seconds)
    ):
        raise ValueError("retry delays must be finite and non-negative")
    window = min(base_delay_seconds, max_delay_seconds)
    for attempt in range(attempts):
        try:
            return await operation()
        except Exception as exc:
            if attempt + 1 >= attempts or (
                not (should_retry or is_transient_dependency_error)(exc)
            ):
                raise
            delay = max(window * random_value(), retry_after_seconds(exc))
            if delay > max_delay_seconds or (
                remaining_seconds is not None and delay >= remaining_seconds()
            ):
                raise
            window = min(window * 2, max_delay_seconds)
            if on_retry is not None:
                on_retry(exc, attempt + 1, delay)
            await asyncio.sleep(delay)
    raise AssertionError("unreachable")


_RETRYABLE_STATUS = frozenset({408, 429, 500, 502, 503, 504})
_NETWORK_ERRNOS = frozenset(
    {
        errno.ECONNABORTED,
        errno.ECONNREFUSED,
        errno.ECONNRESET,
        errno.EPIPE,
        errno.ENETUNREACH,
        errno.EHOSTUNREACH,
        errno.ETIMEDOUT,
    }
)


class DependencyHTTPError(RuntimeError):
    def __init__(self, status_code: int, retry_after: str = "") -> None:
        super().__init__(f"The dependency returned HTTP {status_code}.")
        self.status_code = status_code
        self.retry_after = retry_after


def is_transient_http_status(status_code: int) -> bool:
    return status_code in _RETRYABLE_STATUS


def dependency_status(exc: Exception) -> int | None:
    if isinstance(exc, (httpx.HTTPStatusError, httpx2.HTTPStatusError)):
        return exc.response.status_code
    if isinstance(exc, HTTPError):
        return exc.code
    if isinstance(exc, DependencyHTTPError):
        return exc.status_code
    # Some transports only include the upstream HTTP status in their error text.
    match = re.match(r"^HTTP[ /]+(\d{3})\b", str(exc), flags=re.IGNORECASE)
    return int(match[1]) if match else None


def is_transient_dependency_error(exc: Exception) -> bool:
    """Check whether an idempotent read may be repeated."""
    if isinstance(exc, ExceptionGroup):
        return all(is_transient_dependency_error(error) for error in exc.exceptions)
    if isinstance(exc, (ValueError, TypeError, KeyError, PermissionError)):
        return False
    if (status := dependency_status(exc)) is not None:
        return is_transient_http_status(status)
    if isinstance(exc, URLError):
        return isinstance(exc.reason, Exception) and is_transient_dependency_error(
            exc.reason
        )
    if isinstance(exc, socket.gaierror):
        return exc.errno == socket.EAI_AGAIN
    if isinstance(exc, (httpx.PoolTimeout, httpx2.PoolTimeout)):
        return False
    if isinstance(
        exc,
        (
            TimeoutError,
            ConnectionError,
            httpx.TimeoutException,
            httpx2.TimeoutException,
            httpx.NetworkError,
            httpx2.NetworkError,
            httpx.RemoteProtocolError,
            httpx2.RemoteProtocolError,
        ),
    ):
        return True
    return isinstance(exc, OSError) and exc.errno in _NETWORK_ERRNOS


def retry_after_seconds(exc: Exception) -> float:
    if isinstance(exc, ExceptionGroup):
        return max(map(retry_after_seconds, exc.exceptions))
    if isinstance(exc, (httpx.HTTPStatusError, httpx2.HTTPStatusError)):
        value = exc.response.headers.get("Retry-After", "")
    elif isinstance(exc, HTTPError):
        value = (exc.headers or {}).get("Retry-After", "")
    elif isinstance(exc, DependencyHTTPError):
        value = exc.retry_after
    else:
        return 0.0
    value = value.strip()
    if value.isascii() and value.isdecimal():
        return float(value)
    try:
        when = parsedate_to_datetime(value)
        if when.tzinfo is None:
            when = when.replace(tzinfo=timezone.utc)
        return max(0.0, (when - datetime.now(timezone.utc)).total_seconds())
    except (ValueError, TypeError, OverflowError):
        return 0.0
