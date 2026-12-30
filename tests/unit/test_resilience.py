import asyncio
import unittest
from unittest.mock import AsyncMock, patch

from backend.app.core.resilience import (
    AsyncCircuitBreaker,
    CircuitOpenError,
    CircuitState,
    DependencyHTTPError,
    is_transient_dependency_error,
    retry_async,
)


class ResilienceTests(unittest.TestCase):
    def test_retry_is_finite_and_recovers_from_transient_failure(self) -> None:
        calls = 0

        async def operation() -> str:
            nonlocal calls
            calls += 1
            if calls < 3:
                raise ConnectionError("temporary")
            return "ok"

        result = asyncio.run(retry_async(operation, attempts=3, base_delay_seconds=0))

        self.assertEqual(result, "ok")
        self.assertEqual(calls, 3)

    def test_retry_uses_capped_exponential_full_jitter(self) -> None:
        operation = AsyncMock(side_effect=[ConnectionError, ConnectionError, "ok"])
        retries = []
        with patch(
            "backend.app.core.resilience.asyncio.sleep", new_callable=AsyncMock
        ) as sleep:
            result = asyncio.run(
                retry_async(
                    operation,
                    attempts=3,
                    base_delay_seconds=0.25,
                    max_delay_seconds=0.375,
                    random_value=lambda: 0.5,
                    on_retry=lambda exc, attempt, delay: retries.append(
                        (attempt, delay)
                    ),
                )
            )
        self.assertEqual(result, "ok")
        self.assertEqual(retries, [(1, 0.125), (2, 0.1875)])
        self.assertEqual(
            [call.args for call in sleep.await_args_list], [(0.125,), (0.1875,)]
        )

    def test_transient_classifier_rejects_permanent_errors(self) -> None:
        self.assertTrue(is_transient_dependency_error(TimeoutError("timeout")))
        self.assertTrue(is_transient_dependency_error(RuntimeError("HTTP 503")))
        self.assertTrue(is_transient_dependency_error(RuntimeError("HTTP 429")))
        self.assertFalse(is_transient_dependency_error(ValueError("bad arguments")))
        self.assertFalse(is_transient_dependency_error(RuntimeError("HTTP 403")))
        self.assertFalse(is_transient_dependency_error(RuntimeError("HTTP 501")))
        self.assertFalse(
            is_transient_dependency_error(RuntimeError("deterministic bug"))
        )
        self.assertTrue(is_transient_dependency_error(RuntimeError("HTTP 408")))

    def test_backoff_honors_retry_after_and_stops_at_remaining_deadline(self):
        operation = AsyncMock(side_effect=[DependencyHTTPError(429, "1"), "ok"])
        with patch(
            "backend.app.core.resilience.asyncio.sleep", new_callable=AsyncMock
        ) as sleep:
            result = asyncio.run(retry_async(operation, attempts=2))
        self.assertEqual(result, "ok")
        sleep.assert_awaited_once_with(1.0)

        for hint, budget in (("1", 0.5), ("5", 10.0)):
            with self.subTest(hint=hint, budget=budget):
                operation = AsyncMock(side_effect=DependencyHTTPError(503, hint))
                with self.assertRaises(DependencyHTTPError):
                    asyncio.run(
                        retry_async(
                            operation, attempts=2, remaining_seconds=lambda: budget
                        )
                    )
                operation.assert_awaited_once()

    def test_old_success_cannot_close_open_or_half_open_circuit(self):
        async def run():
            now = [0.0]
            breaker = AsyncCircuitBreaker(
                failure_threshold=1, recovery_timeout_seconds=1, clock=lambda: now[0]
            )
            started, release = asyncio.Event(), asyncio.Event()
            probe_started, release_probe = asyncio.Event(), asyncio.Event()

            async def complete(start, finish):
                start.set()
                await finish.wait()

            async def fail():
                raise TimeoutError

            original = asyncio.create_task(
                breaker.call(lambda: complete(started, release))
            )
            await started.wait()
            with self.assertRaises(TimeoutError):
                await breaker.call(fail)
            now[0] = 2.0
            probe = asyncio.create_task(
                breaker.call(lambda: complete(probe_started, release_probe))
            )
            await probe_started.wait()
            release.set()
            await original
            self.assertEqual(breaker.state, CircuitState.HALF_OPEN)
            with self.assertRaises(CircuitOpenError):
                await breaker.call(fail)
            release_probe.set()
            await probe
            self.assertEqual(breaker.state, CircuitState.CLOSED)

        asyncio.run(run())

    def test_circuit_transitions_closed_open_half_open_closed(self) -> None:
        now = [0.0]
        breaker = AsyncCircuitBreaker(
            failure_threshold=2,
            recovery_timeout_seconds=10,
            clock=lambda: now[0],
        )

        async def fail() -> None:
            raise OSError("dependency down")

        async def succeed() -> str:
            return "healthy"

        with self.assertRaises(OSError):
            asyncio.run(breaker.call(fail))
        with self.assertRaises(OSError):
            asyncio.run(breaker.call(fail))
        self.assertEqual(breaker.state, CircuitState.OPEN)

        with self.assertRaises(CircuitOpenError):
            asyncio.run(breaker.call(succeed))
        now[0] = 11.0
        self.assertEqual(asyncio.run(breaker.call(succeed)), "healthy")
        self.assertEqual(breaker.state, CircuitState.CLOSED)
        self.assertEqual(breaker.failure_count, 0)

    def test_cancelled_probe_allows_next_request_to_check_dependency(self):
        async def run():
            now = [0.0]
            breaker = AsyncCircuitBreaker(
                failure_threshold=1,
                recovery_timeout_seconds=1,
                clock=lambda: now[0],
            )
            started = asyncio.Event()

            async def fail():
                raise OSError("dependency down")

            async def pause():
                started.set()
                await asyncio.Event().wait()

            async def succeed():
                return "healthy"

            with self.assertRaises(OSError):
                await breaker.call(fail)
            now[0] = 2.0
            task = asyncio.create_task(breaker.call(pause))
            await asyncio.wait_for(started.wait(), timeout=1)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
            self.assertEqual(await breaker.call(succeed), "healthy")
            self.assertEqual(breaker.state, CircuitState.CLOSED)

        asyncio.run(run())

    def test_validation_error_does_not_count_as_dependency_failure(self) -> None:
        breaker = AsyncCircuitBreaker(failure_threshold=1)

        async def invalid_request() -> None:
            raise ValueError("bad arguments")

        with self.assertRaises(ValueError):
            asyncio.run(
                breaker.call(
                    invalid_request,
                    should_record_failure=lambda exc: not isinstance(exc, ValueError),
                )
            )

        self.assertEqual(breaker.state, CircuitState.CLOSED)
        self.assertEqual(breaker.failure_count, 0)


if __name__ == "__main__":
    unittest.main()
