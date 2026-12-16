"""Tests for pv_ml_learner.open_meteo_fetcher.

A scripted fake replaces ``aiohttp.ClientSession`` at the HTTP boundary, and
``helper_common.open_meteo_http._sleep`` is patched so retries do not wait.
The success-path payload is a recorded Historical Forecast API response for
2026-06-01 at the De Bilt area (``fixtures/open_meteo_historical_forecast.json``).

Tests verify:
- The variable mapping and the -1 h shift to hour-start keys.
- Hours with null radiation are dropped; null optional variables become None.
- A forecast snapshot starts at the current hour and is truncated to the
  configured horizon.
- Request parameters: UTC, m/s, ``models`` and ``apikey`` only when set.
- Transient statuses are retried; 429, 400 with a reason, 401 and 403, and
  network failures map to the documented error types.
"""

from __future__ import annotations

import copy
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, patch

import aiohttp
import pytest

from pv_ml_learner.config import OpenMeteoConfig, SiteConfig
from pv_ml_learner.storage import ForecastRow, WeatherHistoryRow

_FIXTURE = Path(__file__).parent / "fixtures" / "open_meteo_historical_forecast.json"

# Hour-start keys for the recorded day, computed independently of the code
# under test. The response labels run 2026-06-01T00:00 .. T23:00 and each label
# is the end of the hour it describes.
_TS_2026_05_31_23 = 1_780_268_400
_TS_2026_06_01_08 = 1_780_300_800
_TS_2026_06_01_22 = 1_780_351_200

_SITE = SiteConfig(latitude=52.1, longitude=5.18)


def _recorded() -> dict[str, Any]:
    return json.loads(_FIXTURE.read_text())


class _FakeResponse:
    """The subset of aiohttp.ClientResponse the fetcher and session read."""

    def __init__(self, status: int, body: Any) -> None:
        self.status = status
        self._text = body if isinstance(body, str) else json.dumps(body)

    async def text(self) -> str:
        return self._text

    def release(self) -> None:
        pass


class _FakeClientSession:
    """Replays one scripted outcome per request.

    Each script entry is a ``(status, body)`` tuple or an exception instance.
    """

    def __init__(self, script: list[Any]) -> None:
        self._script = list(script)
        self.calls: list[tuple[str, str, dict[str, Any]]] = []

    def __call__(self, *args: Any, **kwargs: Any) -> _FakeClientSession:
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


@pytest.fixture
def no_sleep():
    with patch("helper_common.open_meteo_http._sleep", new=AsyncMock()):
        yield


def _serve(*script: Any) -> _FakeClientSession:
    return _FakeClientSession(list(script))


def _history(fake: _FakeClientSession, api: OpenMeteoConfig | None = None, **kwargs: Any):
    from pv_ml_learner.open_meteo_fetcher import fetch_weather_history_ranges

    with patch("pv_ml_learner.open_meteo_fetcher.ClientSession", new=fake):
        return fetch_weather_history_ranges(
            api=api or OpenMeteoConfig(),
            site=_SITE,
            ranges=[(
                kwargs.get("start_ts", _TS_2026_05_31_23),
                kwargs.get("end_ts", _TS_2026_06_01_22),
            )],
        )


class TestWeatherHistory:
    def test_maps_variables_and_shifts_to_hour_start(self, no_sleep) -> None:
        rows = _history(_serve((200, _recorded())))

        assert len(rows) == 24
        assert rows[0].hour_utc == _TS_2026_05_31_23
        assert rows[-1].hour_utc == _TS_2026_06_01_22
        # Label 2026-06-01T09:00 describes 08:00-09:00 and is keyed at 08:00.
        assert rows[9] == WeatherHistoryRow(
            hour_utc=_TS_2026_06_01_08,
            ghi_wm2=614.0,
            wind_ms=2.4,
            temp_c=20.3,
            rain_mm=0.0,
            direct_wm2=427.1,
            diffuse_wm2=186.9,
            snowfall_cm=0.0,
            snow_depth_m=0.0,
        )

    def test_missing_radiation_split_and_snow_become_none(self, no_sleep) -> None:
        payload = copy.deepcopy(_recorded())
        hourly = payload["hourly"]
        # Label T09:00 is keyed at 08:00.
        for name in ("direct_radiation", "diffuse_radiation", "snowfall", "snow_depth"):
            hourly[name][9] = None

        rows = _history(_serve((200, payload)))

        eight = {row.hour_utc: row for row in rows}[_TS_2026_06_01_08]
        assert (eight.direct_wm2, eight.diffuse_wm2, eight.snowfall_cm, eight.snow_depth_m) == (
            None,
            None,
            None,
            None,
        )

    def test_drops_hours_without_radiation_and_keeps_missing_optionals_as_none(
        self, no_sleep
    ) -> None:
        payload = copy.deepcopy(_recorded())
        hourly = payload["hourly"]
        hourly["shortwave_radiation"][9] = None
        hourly["precipitation"][10] = None
        hourly["temperature_2m"][11] = None
        hourly["wind_speed_10m"][11] = None

        rows = _history(_serve((200, payload)))

        assert len(rows) == 22
        keyed = {row.hour_utc: row for row in rows}
        assert _TS_2026_06_01_08 not in keyed
        assert _TS_2026_06_01_08 + 3600 not in keyed
        ten = keyed[_TS_2026_06_01_08 + 2 * 3600]
        assert (ten.ghi_wm2, ten.temp_c, ten.wind_ms) == (668.0, None, None)

    def test_limits_rows_to_requested_range(self, no_sleep) -> None:
        rows = _history(
            _serve((200, _recorded())),
            start_ts=_TS_2026_06_01_08,
            end_ts=_TS_2026_06_01_08 + 3600,
        )

        assert [row.hour_utc for row in rows] == [
            _TS_2026_06_01_08,
            _TS_2026_06_01_08 + 3600,
        ]

    def test_requests_the_historical_endpoint_with_dates_covering_the_range(
        self, no_sleep
    ) -> None:
        fake = _serve((200, _recorded()))
        _history(fake)

        [(method, url, kwargs)] = fake.calls
        assert (method, url) == (
            "GET",
            "https://historical-forecast-api.open-meteo.com/v1/forecast",
        )
        params = kwargs["params"]
        assert params["start_date"] == "2026-05-31"
        assert params["end_date"] == "2026-06-01"
        assert params["hourly"] == (
            "shortwave_radiation,temperature_2m,wind_speed_10m,precipitation,"
            "direct_radiation,diffuse_radiation,snowfall,snow_depth"
        )
        assert params["timezone"] == "UTC"
        assert params["wind_speed_unit"] == "ms"
        assert "models" not in params
        assert "apikey" not in params

    def test_passes_weather_model_and_api_key_when_set(self, no_sleep) -> None:
        fake = _serve((200, _recorded()))
        _history(fake, api=OpenMeteoConfig(api_key="secret", weather_model="icon_seamless"))

        params = fake.calls[0][2]["params"]
        assert params["models"] == "icon_seamless"
        assert params["apikey"] == "secret"


class TestWeatherHistoryRanges:
    def test_consecutive_ranges_are_spaced_and_combined(self) -> None:
        from helper_common.open_meteo_http import REQUEST_SPACING_S

        from pv_ml_learner.open_meteo_fetcher import fetch_weather_history_ranges

        fake = _serve((200, _recorded()), (200, _recorded()))
        sleep = AsyncMock()
        with (
            patch("helper_common.open_meteo_http._sleep", new=sleep),
            patch("pv_ml_learner.open_meteo_fetcher.ClientSession", new=fake),
        ):
            rows = fetch_weather_history_ranges(
                api=OpenMeteoConfig(),
                site=_SITE,
                ranges=[
                    (_TS_2026_05_31_23, _TS_2026_06_01_08),
                    (_TS_2026_06_01_08 + 3600, _TS_2026_06_01_22),
                ],
            )

        assert len(fake.calls) == 2
        # One gap between the two requests, none before the first.
        assert [call.args for call in sleep.await_args_list] == [(REQUEST_SPACING_S,)]
        assert [row.hour_utc for row in rows] == [
            _TS_2026_05_31_23 + i * 3600 for i in range(24)
        ]


def _snapshot(
    fake: _FakeClientSession,
    api: OpenMeteoConfig | None = None,
    now: datetime = datetime(2026, 6, 1, 8, 30, tzinfo=timezone.utc),
) -> list[ForecastRow]:
    from pv_ml_learner.open_meteo_fetcher import fetch_forecast_snapshot

    with patch("pv_ml_learner.open_meteo_fetcher.ClientSession", new=fake):
        return fetch_forecast_snapshot(
            api=api or OpenMeteoConfig(forecast_horizon_hours=3), site=_SITE, now=now
        )


class TestForecastSnapshot:
    def test_starts_at_current_hour_and_is_truncated_to_horizon(self, no_sleep) -> None:
        rows = _snapshot(_serve((200, _recorded())))

        assert [row.step_ts for row in rows] == [
            _TS_2026_06_01_08,
            _TS_2026_06_01_08 + 3600,
            _TS_2026_06_01_08 + 2 * 3600,
        ]
        assert rows[0] == ForecastRow(
            step_ts=_TS_2026_06_01_08,
            ghi_wm2=614.0,
            temp_c=20.3,
            wind_ms=2.4,
            rain_mm=0.0,
            direct_wm2=427.1,
            diffuse_wm2=186.9,
            snowfall_cm=0.0,
            snow_depth_m=0.0,
        )

    def test_keeps_steps_with_missing_radiation_split_or_snow(self, no_sleep) -> None:
        payload = copy.deepcopy(_recorded())
        # Label T10:00 is keyed at 09:00, the second step of the snapshot.
        payload["hourly"]["snow_depth"][10] = None
        payload["hourly"]["direct_radiation"][10] = None

        rows = _snapshot(_serve((200, payload)))

        nine = {row.step_ts: row for row in rows}[_TS_2026_06_01_08 + 3600]
        assert (nine.snow_depth_m, nine.direct_wm2, nine.diffuse_wm2) == (None, None, 260.5)

    def test_drops_steps_with_any_null_variable(self, no_sleep) -> None:
        payload = copy.deepcopy(_recorded())
        # Label T10:00 is keyed at 09:00, the second step of the snapshot.
        payload["hourly"]["temperature_2m"][10] = None

        rows = _snapshot(_serve((200, payload)))

        assert _TS_2026_06_01_08 + 3600 not in [row.step_ts for row in rows]

    def test_requests_the_forecast_endpoint_for_the_horizon(self, no_sleep) -> None:
        fake = _serve((200, _recorded()))
        _snapshot(fake, api=OpenMeteoConfig(forecast_horizon_hours=3, weather_model="icon_d2"))

        [(method, url, kwargs)] = fake.calls
        assert (method, url) == ("GET", "https://api.open-meteo.com/v1/forecast")
        params = kwargs["params"]
        # forecast_hours counts from the label of the current hour, which the
        # -1 h shift keys at the previous hour, so one extra step is requested.
        assert params["forecast_hours"] == "4"
        assert params["timezone"] == "UTC"
        assert params["wind_speed_unit"] == "ms"
        assert params["models"] == "icon_d2"
        assert "start_date" not in params


class TestErrors:
    def test_transient_status_is_retried(self, no_sleep) -> None:
        fake = _serve((503, {"reason": "The service is overloaded", "error": True}), (200, _recorded()))

        rows = _history(fake)

        assert len(fake.calls) == 2
        assert len(rows) == 24

    def test_exhausted_retries_raise_fetch_error(self, no_sleep) -> None:
        from helper_common.open_meteo_http import REQUEST_ATTEMPTS
        from pv_ml_learner.open_meteo_fetcher import ConfigurationError, FetchError

        fake = _serve(*[(503, "overloaded")] * REQUEST_ATTEMPTS)

        with pytest.raises(FetchError, match="503") as info:
            _history(fake)
        assert not isinstance(info.value, ConfigurationError)

    def test_rate_limit_raises_ratelimit_error_with_backoff(self, no_sleep) -> None:
        from pv_ml_learner.open_meteo_fetcher import RatelimitError

        before = datetime.now(tz=timezone.utc)
        fake = _serve((429, {"reason": "Daily API request limit exceeded", "error": True}))

        with pytest.raises(RatelimitError) as info:
            _history(fake)

        assert len(fake.calls) == 1
        assert info.value.reset_at >= before + timedelta(minutes=15)

    def test_bad_request_with_reason_raises_configuration_error(self, no_sleep) -> None:
        from pv_ml_learner.open_meteo_fetcher import ConfigurationError

        reason = "Invalid value: Cannot initialize MultiDomains from invalid String value nope"
        fake = _serve((400, {"reason": reason, "error": True}))

        with pytest.raises(ConfigurationError, match="MultiDomains"):
            _history(fake)

    def test_bad_request_without_reason_raises_fetch_error(self, no_sleep) -> None:
        from pv_ml_learner.open_meteo_fetcher import ConfigurationError, FetchError

        with pytest.raises(FetchError) as info:
            _history(_serve((400, "<html>Bad Request</html>")))
        assert not isinstance(info.value, ConfigurationError)

    @pytest.mark.parametrize("status", [401, 403])
    def test_rejected_api_key_raises_configuration_error(self, no_sleep, status: int) -> None:
        from pv_ml_learner.open_meteo_fetcher import ConfigurationError

        with pytest.raises(ConfigurationError, match=str(status)):
            _snapshot(_serve((status, {"reason": "API key invalid", "error": True})))

    @pytest.mark.parametrize(
        "error",
        [aiohttp.ClientConnectionError("connection refused"), TimeoutError()],
        ids=["connection", "timeout"],
    )
    def test_network_failure_raises_fetch_error(self, no_sleep, error: Exception) -> None:
        from helper_common.open_meteo_http import REQUEST_ATTEMPTS
        from pv_ml_learner.open_meteo_fetcher import FetchError

        with pytest.raises(FetchError):
            _history(_serve(*[error] * REQUEST_ATTEMPTS))

    @pytest.mark.parametrize(
        "body",
        [
            {"hourly": {"time": []}},
            {"hourly": {**_recorded()["hourly"], "precipitation": [0.0]}},
            {"hourly": {**_recorded()["hourly"], "time": ["not a time"]}},
        ],
        ids=["missing-variables", "short-series", "bad-label"],
    )
    def test_unexpected_body_raises_fetch_error(self, no_sleep, body: dict) -> None:
        from pv_ml_learner.open_meteo_fetcher import FetchError

        with pytest.raises(FetchError, match="expected shape"):
            _history(_serve((200, body)))
