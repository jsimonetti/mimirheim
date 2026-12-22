"""Unit tests for baseload_weather.openmeteo.

A scripted fake replaces ``aiohttp.ClientSession`` at the HTTP boundary, so no
real API calls are made, and ``helper_common.open_meteo_http._sleep`` is
patched so retries do not wait. The retry policy itself is tested in
``helper_common``; these tests cover how this client uses it.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import AsyncMock, patch

import aiohttp
import pytest

from baseload_weather.config import WeatherForecastConfig
from baseload_weather.openmeteo import FetchError, RatelimitError, fetch_hourly_temperature

URL = "https://api.open-meteo.com/v1/forecast"
S = datetime(2026, 1, 10, 12, tzinfo=UTC)
E = S + timedelta(hours=4)
CFG = WeatherForecastConfig(latitude=52.0, longitude=5.1)


class _FakeResponse:
    """The subset of aiohttp.ClientResponse the client and session read."""

    def __init__(self, status: int, body: Any) -> None:
        self.status = status
        if isinstance(body, bytes):
            self._raw = body
        else:
            self._raw = (body if isinstance(body, str) else json.dumps(body)).encode()

    async def text(self, errors: str = "strict") -> str:
        return self._raw.decode("utf-8", errors=errors)

    def release(self) -> None:
        pass


class _FakeClientSession:
    """Replays one scripted outcome per request.

    Each script entry is a ``(status, body)`` tuple or an exception instance.
    """

    def __init__(self, script: list[Any]) -> None:
        self._script = list(script)
        self.calls: list[tuple[str, str, dict[str, Any]]] = []
        self.session_kwargs: dict[str, Any] = {}

    def __call__(self, *args: Any, **kwargs: Any) -> _FakeClientSession:
        self.session_kwargs = kwargs
        return self

    async def __aenter__(self) -> _FakeClientSession:
        return self

    async def __aexit__(self, *exc: object) -> None:
        return None

    async def request(self, method: str, url: str, **kwargs: Any) -> _FakeResponse:
        self.calls.append((method, url, kwargs))
        outcome = self._script.pop(0)
        if isinstance(outcome, BaseException):
            raise outcome
        status, body = outcome
        return _FakeResponse(status, body)


@pytest.fixture(autouse=True)
def _no_sleep() -> Iterator[AsyncMock]:
    with patch("helper_common.open_meteo_http._sleep", new=AsyncMock()) as sleep:
        yield sleep


def _fetch(
    *script: Any, config: WeatherForecastConfig = CFG, start: datetime = S, end: datetime = E
) -> tuple[dict[int, float], _FakeClientSession]:
    fake = _FakeClientSession(list(script))
    with patch("baseload_weather.openmeteo.ClientSession", new=fake):
        return fetch_hourly_temperature(config, start=start, end=end), fake


def _fails(*script: Any) -> _FakeClientSession:
    """Run a fetch that must raise; return the fake for call inspection."""
    fake = _FakeClientSession(list(script))
    with patch("baseload_weather.openmeteo.ClientSession", new=fake):
        fetch_hourly_temperature(CFG, start=S, end=E)
    return fake


def _body(start: datetime, values: list[float | None]) -> dict[str, Any]:
    """Build an Open-Meteo hourly response starting at ``start`` (UTC)."""
    times = [(start + timedelta(hours=i)).strftime("%Y-%m-%dT%H:%M") for i in range(len(values))]
    return {"hourly": {"time": times, "temperature_2m": values}}


def _full_body() -> dict[str, Any]:
    """Cover S - 24 h through E inclusive (29 hours)."""
    start = S - timedelta(hours=24)
    return _body(start, [float(i) for i in range(29)])


def test_request_parameters() -> None:
    _, fake = _fetch((200, _full_body()))
    method, url, kwargs = fake.calls[-1]
    params = kwargs["params"]
    assert (method, url) == ("GET", URL)
    assert params["latitude"] == "52.0"
    assert params["longitude"] == "5.1"
    assert params["hourly"] == "temperature_2m"
    assert params["timezone"] == "UTC"
    assert params["temperature_unit"] == "celsius"
    assert params["start_hour"] == "2026-01-09T12:00"
    assert params["end_hour"] == "2026-01-10T16:00"


def test_returns_hours_keyed_by_utc_epoch_including_lag_window() -> None:
    temps, _ = _fetch((200, _full_body()))
    first = int((S - timedelta(hours=24)).timestamp())
    assert temps[first] == 0.0
    assert temps[int(S.timestamp())] == 24.0
    assert temps[int(E.timestamp())] == 28.0
    assert len(temps) == 29


def test_custom_base_url() -> None:
    cfg = WeatherForecastConfig(latitude=1.0, longitude=2.0, base_url="http://meteo.local:8080/")
    _, fake = _fetch((200, _full_body()), config=cfg)
    assert fake.calls[-1][1] == "http://meteo.local:8080/v1/forecast"


def test_configured_timeout_applies_to_the_session() -> None:
    cfg = WeatherForecastConfig(latitude=52.0, longitude=5.1, timeout_s=7.0)
    _, fake = _fetch((200, _full_body()), config=cfg)
    assert fake.session_kwargs["timeout"] == aiohttp.ClientTimeout(total=7.0)


def test_null_in_lag_window_is_skipped() -> None:
    body = _full_body()
    body["hourly"]["temperature_2m"][0] = None
    temps, _ = _fetch((200, body))
    assert int((S - timedelta(hours=24)).timestamp()) not in temps


def test_missing_hour_in_horizon_raises() -> None:
    body = _full_body()
    body["hourly"]["temperature_2m"][26] = None  # S + 2 h
    with pytest.raises(FetchError, match="cover"):
        _fails((200, body))


def test_short_response_raises() -> None:
    with pytest.raises(FetchError, match="cover"):
        _fails((200, _body(S - timedelta(hours=24), [1.0] * 27)))


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"hourly": {}},
        {"hourly": {"time": ["2026-01-10T12:00"], "temperature_2m": []}},
        {"hourly": {"time": ["not-a-time"], "temperature_2m": [1.0]}},
        {"hourly": {"time": ["2026-01-10T12:00"], "temperature_2m": ["warm"]}},
        [1, 2, 3],
    ],
)
def test_malformed_body_raises(payload: Any) -> None:
    with pytest.raises(FetchError):
        _fails((200, payload))


def test_non_json_body_raises() -> None:
    with pytest.raises(FetchError, match="not JSON"):
        _fails((200, "<html>"))


@pytest.mark.parametrize("status", [502, 503, 504])
def test_transient_status_retried_then_succeeds(status: int) -> None:
    temps, fake = _fetch((status, ""), (status, ""), (200, _full_body()))
    assert len(fake.calls) == 3
    assert len(temps) == 29


def test_transient_status_gives_up_after_four_attempts() -> None:
    fake = _FakeClientSession([(503, {"reason": "The service is overloaded"})] * 4)
    with (
        patch("baseload_weather.openmeteo.ClientSession", new=fake),
        pytest.raises(FetchError, match="503.*overloaded"),
    ):
        fetch_hourly_temperature(CFG, start=S, end=E)
    assert len(fake.calls) == 4


def test_connection_error_retried() -> None:
    _, fake = _fetch(aiohttp.ClientConnectionError("down"), (200, _full_body()))
    assert len(fake.calls) == 2


def test_connection_error_gives_up() -> None:
    with pytest.raises(FetchError, match="request failed"):
        _fails(*[aiohttp.ClientConnectionError("down")] * 4)


def test_timeout_gives_up() -> None:
    with pytest.raises(FetchError, match="timed out"):
        _fails(*[TimeoutError()] * 4)


def test_rate_limit_not_retried_and_reports_reset() -> None:
    fake = _FakeClientSession([(429, {"reason": "Too many requests"})])
    before = datetime.now(UTC)
    with (
        patch("baseload_weather.openmeteo.ClientSession", new=fake),
        pytest.raises(RatelimitError) as excinfo,
    ):
        fetch_hourly_temperature(CFG, start=S, end=E)
    assert len(fake.calls) == 1
    reset = excinfo.value.reset_at
    assert before + timedelta(minutes=15) <= reset <= datetime.now(UTC) + timedelta(minutes=15)


def test_rate_limit_with_undecodable_body_still_suppresses() -> None:
    with pytest.raises(RatelimitError):
        _fails((429, b"\xff\xfe rate limited"))


def test_undecodable_body_is_a_fetch_error() -> None:
    with pytest.raises(FetchError, match="not JSON"):
        _fails((200, b"\xff\xfe"))


def test_rate_limit_is_a_fetch_error() -> None:
    # The daemon catches RatelimitError first; anything else catching
    # FetchError still sees a rate limit as a failed fetch.
    assert issubclass(RatelimitError, FetchError)


def test_client_error_reports_api_reason_without_retry() -> None:
    fake = _FakeClientSession([(400, {"error": True, "reason": "Latitude must be in range"})])
    with (
        patch("baseload_weather.openmeteo.ClientSession", new=fake),
        pytest.raises(FetchError, match="Latitude must be in range"),
    ):
        fetch_hourly_temperature(CFG, start=S, end=E)
    assert len(fake.calls) == 1


def test_naive_datetimes_rejected() -> None:
    with pytest.raises(ValueError):
        fetch_hourly_temperature(CFG, start=S.replace(tzinfo=None), end=E)


def test_unaligned_hours_rejected() -> None:
    with pytest.raises(ValueError):
        fetch_hourly_temperature(CFG, start=S + timedelta(minutes=30), end=E)


def test_end_before_start_rejected() -> None:
    with pytest.raises(ValueError):
        fetch_hourly_temperature(CFG, start=E, end=S)


@pytest.mark.parametrize("index", [0, 26])  # lag window, horizon
@pytest.mark.parametrize("raw", ["NaN", "Infinity", "-Infinity", "1e309"])
def test_non_finite_temperature_rejected(index: int, raw: str) -> None:
    body = _full_body()
    values = body["hourly"]["temperature_2m"]
    times = body["hourly"]["time"]
    # json.dumps cannot emit these tokens portably, so build the body by hand.
    text = (
        '{"hourly": {"time": ['
        + ",".join(f'"{t}"' for t in times)
        + '], "temperature_2m": ['
        + ",".join(raw if i == index else repr(v) for i, v in enumerate(values))
        + "]}}"
    )
    with pytest.raises(FetchError, match="finite"):
        _fails((200, text))
