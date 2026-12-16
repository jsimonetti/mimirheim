"""Unit tests for how pv_openmeteo.fetcher wires in the shared retrying session.

Open-Meteo's free API answers a share of requests with ``503 The service is
overloaded``. The library issues one request per plane and turns any 502 or 503
into a connection error, so without a retry a single overloaded response drops
the whole array for the cycle.

The retry itself lives in ``helper_common.open_meteo_http`` and is tested there.
These tests run the real library against a fake HTTP session to confirm that
``fetch_array`` routes every plane request through it and maps the outcomes to
its own errors. ``asyncio.sleep`` is replaced through
``helper_common.open_meteo_http._sleep`` so no test waits for real.

Tests verify:
- A 503 on one plane is retried for that plane only; the array publishes and the
  request count is the plane count plus one.
- When every attempt fails, FetchError is raised after REQUEST_ATTEMPTS requests,
  for transient statuses, connection errors and plain timeouts.
- A 429 is not retried and still surfaces as RatelimitError.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any
from unittest.mock import AsyncMock, patch

import aiohttp
import pytest
from helper_common.open_meteo_http import REQUEST_ATTEMPTS

from pv_openmeteo.config import ArrayConfig, OpenMeteoApiConfig
from helper_common.open_meteo_http import FetchError, RatelimitError
from pv_openmeteo.fetcher import fetch_array

_DAY = int(datetime(2026, 10, 17, tzinfo=timezone.utc).timestamp())
_NOON = _DAY + 12 * 3600


def _forecast_body() -> dict[str, Any]:
    """Return a minimal valid /v1/forecast response: four quarter hours at noon."""
    times = [_NOON + 900 * i for i in range(4)]
    values = [500.0] * len(times)
    return {
        "utc_offset_seconds": 0,
        "minutely_15": {
            "time": times,
            "temperature_2m": [15.0] * len(times),
            "global_tilted_irradiance": values,
            "global_tilted_irradiance_instant": values,
            "diffuse_radiation": [100.0] * len(times),
            "diffuse_radiation_instant": [100.0] * len(times),
            "direct_radiation": [400.0] * len(times),
            "direct_radiation_instant": [400.0] * len(times),
            "snow_depth": [0.0] * len(times),
        },
        "daily": {
            "time": [_DAY],
            "sunrise": [_DAY + 6 * 3600],
            "sunset": [_DAY + 18 * 3600],
        },
    }


class _FakeResponse:
    """The subset of aiohttp.ClientResponse the library and the retry read."""

    def __init__(self, status: int, body: Any) -> None:
        self.status = status
        self._text = json.dumps(body)
        self.headers = {"Content-Type": "application/json; charset=utf-8"}
        self.released = False

    async def json(self) -> Any:
        return json.loads(self._text)

    async def text(self) -> str:
        return self._text

    def release(self) -> None:
        self.released = True

    def raise_for_status(self) -> None:
        if self.status >= 400:
            raise aiohttp.ClientResponseError(
                request_info=None,  # type: ignore[arg-type]
                history=(),
                status=self.status,
            )


_OK = "ok"


class _FakeSession:
    """Replays a scripted outcome per request, keyed by plane azimuth.

    Each script entry is ``_OK``, an HTTP status code, or an exception instance.
    Requests beyond the end of a plane's script succeed.
    """

    def __init__(self, scripts: dict[str, list[Any]]) -> None:
        self._scripts = {key: list(value) for key, value in scripts.items()}
        self.requests: list[str] = []
        self.closed = False

    async def request(
        self, method: str, url: str, *, params: dict[str, Any] | None = None
    ) -> _FakeResponse:
        azimuth = (params or {})["azimuth"]
        self.requests.append(azimuth)
        script = self._scripts.get(azimuth, [])
        outcome = script.pop(0) if script else _OK
        if isinstance(outcome, BaseException):
            raise outcome
        if outcome == _OK:
            return _FakeResponse(200, _forecast_body())
        if outcome == 503:
            return _FakeResponse(503, {"error": True, "reason": "The service is overloaded"})
        return _FakeResponse(outcome, {"error": True, "reason": f"status {outcome}"})

    async def __aenter__(self) -> _FakeSession:
        return self

    async def __aexit__(self, *_exc_info: object) -> None:
        self.closed = True


def _array() -> ArrayConfig:
    plane = {
        "declination": 25,
        "peak_power_kwp": 1.0,
        "latitude": 52.0,
        "longitude": 5.0,
    }
    return ArrayConfig.model_validate(
        {
            "planes": [
                {**plane, "azimuth": -90},
                {**plane, "azimuth": 90},
            ]
        }
    )


async def _fetch(session: _FakeSession) -> tuple[dict[datetime, float], AsyncMock]:
    sleep = AsyncMock()
    with (
        patch("pv_openmeteo.fetcher.ClientSession", return_value=session),
        patch("helper_common.open_meteo_http._sleep", sleep),
    ):
        series = await fetch_array(array=_array(), api=OpenMeteoApiConfig(past_hours=0.0))
    return series, sleep


async def test_one_overloaded_plane_is_retried_and_the_array_publishes() -> None:
    session = _FakeSession({"90.0": [503]})
    series, _ = await _fetch(session)

    assert series
    # Two planes plus one retry for the plane that was overloaded. The healthy
    # plane is not fetched again.
    assert session.requests == ["-90.0", "90.0", "90.0"]
    assert session.closed


@pytest.mark.parametrize(
    "failure",
    [503, aiohttp.ClientConnectionError("down"), TimeoutError()],
    ids=["status-503", "connection-error", "timeout"],
)
async def test_exhausted_retries_raise_fetch_error(failure: Any) -> None:
    # Plain TimeoutError is not an aiohttp.ClientError, so it needs its own
    # wrapping; otherwise it escapes the per-array FetchError handler.
    session = _FakeSession({"-90.0": [failure] * REQUEST_ATTEMPTS})
    with pytest.raises(FetchError):
        await _fetch(session)

    assert session.requests == ["-90.0"] * REQUEST_ATTEMPTS
    assert session.closed


async def test_ratelimit_is_not_retried() -> None:
    session = _FakeSession({"-90.0": [429]})
    with pytest.raises(RatelimitError):
        await _fetch(session)

    assert session.requests == ["-90.0"]
