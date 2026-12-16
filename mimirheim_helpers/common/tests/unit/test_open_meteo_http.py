"""Unit tests for helper_common.open_meteo_http.RetryingSession.

The session sits between an Open-Meteo client and a real aiohttp session and
retries transient failures per request. These tests drive it with a scripted
fake session. ``asyncio.sleep`` is replaced through
``helper_common.open_meteo_http._sleep`` so no test waits for real.

Tests verify:
- 502, 503 and 504 responses are retried until a non-transient response arrives.
- Connection errors and timeouts are retried the same way.
- When every attempt fails, the last transient response is returned, or the
  last exception re-raised, after REQUEST_ATTEMPTS requests.
- 429 and other non-transient statuses are returned without a retry.
- A transient response whose body cannot be read is still retried.
- Retries back off exponentially and consecutive requests are spaced apart.
- A retried response's status and Open-Meteo ``reason`` are logged.
"""

from __future__ import annotations

import json
import logging
from typing import Any
from unittest.mock import AsyncMock, patch

import aiohttp
import pytest

from helper_common import open_meteo_http
from helper_common.open_meteo_http import (
    REQUEST_ATTEMPTS,
    REQUEST_SPACING_S,
    RETRY_BASE_DELAY_S,
    RetryingSession,
)

_URL = "https://api.open-meteo.com/v1/forecast"
_SLOW_BODY = "503 with a body read that times out"


class _FakeResponse:
    """The subset of aiohttp.ClientResponse the session reads."""

    def __init__(self, status: int, body: Any, *, body_times_out: bool = False) -> None:
        self.status = status
        self._text = json.dumps(body)
        self._body_times_out = body_times_out
        self.released = False

    async def text(self) -> str:
        if self._body_times_out:
            raise TimeoutError()
        return self._text

    def release(self) -> None:
        self.released = True


class _FakeSession:
    """Replays a scripted outcome per request; requests past the script get 200.

    Each script entry is ``_SLOW_BODY``, an HTTP status code, or an exception
    instance.
    """

    def __init__(self, script: list[Any]) -> None:
        self._script = list(script)
        self.calls: list[tuple[str, str, dict[str, Any]]] = []
        self.responses: list[_FakeResponse] = []

    async def request(self, method: str, url: str, **kwargs: Any) -> _FakeResponse:
        self.calls.append((method, url, kwargs))
        outcome = self._script.pop(0) if self._script else 200
        if isinstance(outcome, BaseException):
            raise outcome
        if outcome == _SLOW_BODY:
            response = _FakeResponse(503, {}, body_times_out=True)
        elif outcome == 503:
            response = _FakeResponse(503, {"error": True, "reason": "The service is overloaded"})
        else:
            response = _FakeResponse(outcome, {"error": outcome >= 400, "reason": f"status {outcome}"})
        self.responses.append(response)
        return response


async def _send(session: _FakeSession, requests: int = 1) -> tuple[list[_FakeResponse], AsyncMock]:
    sleep = AsyncMock()
    retrying = RetryingSession(session)  # type: ignore[arg-type]
    with patch("helper_common.open_meteo_http._sleep", sleep):
        results = [await retrying.request("GET", _URL, params={"n": i}) for i in range(requests)]
    return results, sleep


@pytest.mark.parametrize("status", [502, 503, 504])
async def test_transient_status_is_retried(status: int) -> None:
    session = _FakeSession([status])
    [response], _ = await _send(session)

    assert response.status == 200
    assert len(session.calls) == 2
    # The discarded transient response is released back to the pool.
    assert session.responses[0].released


async def test_request_arguments_are_passed_through_on_every_attempt() -> None:
    session = _FakeSession([503])
    await _send(session)

    assert session.calls == [("GET", _URL, {"params": {"n": 0}})] * 2


@pytest.mark.parametrize(
    "error",
    [aiohttp.ClientConnectionError("reset by peer"), TimeoutError()],
)
async def test_connection_errors_are_retried(error: BaseException) -> None:
    session = _FakeSession([error])
    [response], _ = await _send(session)

    assert response.status == 200
    assert len(session.calls) == 2


async def test_exhausted_transient_statuses_return_the_last_response() -> None:
    session = _FakeSession([503] * REQUEST_ATTEMPTS)
    [response], _ = await _send(session)

    assert response.status == 503
    assert response is session.responses[-1]
    assert not response.released
    assert len(session.calls) == REQUEST_ATTEMPTS


@pytest.mark.parametrize(
    "error",
    [aiohttp.ClientConnectionError("down"), TimeoutError()],
)
async def test_exhausted_connection_errors_reraise(error: BaseException) -> None:
    session = _FakeSession([error] * REQUEST_ATTEMPTS)
    with pytest.raises(type(error)):
        await _send(session)

    assert len(session.calls) == REQUEST_ATTEMPTS


@pytest.mark.parametrize("status", [400, 429, 500])
async def test_non_transient_status_is_returned_without_retry(status: int) -> None:
    session = _FakeSession([status])
    [response], _ = await _send(session)

    assert response.status == status
    assert len(session.calls) == 1


async def test_unreadable_error_body_is_still_retried() -> None:
    session = _FakeSession([_SLOW_BODY])
    [response], _ = await _send(session)

    assert response.status == 200
    assert len(session.calls) == 2


async def test_retry_backs_off_exponentially() -> None:
    session = _FakeSession([503, 503])
    _, sleep = await _send(session)

    delays = [call.args[0] for call in sleep.await_args_list]
    assert len(delays) == 2
    base = RETRY_BASE_DELAY_S
    # Base delay doubled per retry, plus up to one base delay of jitter.
    assert base <= delays[0] < 2 * base
    assert 2 * base <= delays[1] < 3 * base


async def test_consecutive_requests_are_spaced_apart() -> None:
    session = _FakeSession([])
    _, sleep = await _send(session, requests=3)

    # The first request goes out immediately; each later one waits the gap.
    assert [call.args[0] for call in sleep.await_args_list] == [REQUEST_SPACING_S] * 2


async def test_retried_status_and_reason_are_logged(
    caplog: pytest.LogCaptureFixture,
) -> None:
    session = _FakeSession([503])
    with caplog.at_level(logging.WARNING, logger=open_meteo_http.logger.name):
        await _send(session)

    messages = [record.getMessage() for record in caplog.records]
    assert any("503" in m and "The service is overloaded" in m for m in messages)
