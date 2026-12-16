"""Fetches weather history and forecast snapshots from Open-Meteo.

This module provides two synchronous functions:

- ``fetch_weather_history_ranges`` reads archived model runs from the
  Open-Meteo Historical Forecast API for one or more time ranges, spacing the
  requests through one session. Training uses these rows.
- ``fetch_forecast_snapshot`` reads the current forecast from the Open-Meteo
  Forecast API for the configured horizon. Inference uses these rows.

Both call the raw ``/v1/forecast`` endpoint with JSON responses, through
``helper_common.open_meteo_http.RetryingSession``, and drive the async request
with ``asyncio.run``. Open-Meteo labels each hourly value with the end of the
hour it describes; every row is shifted by -1 h so it is keyed by hour start.

What this module does not do:
- It does not choose the ingest window or split it into chunks. The daemon does.
- It does not write to the database or publish MQTT messages.
"""

from __future__ import annotations

import asyncio
import calendar
import json
import logging
from datetime import datetime, timezone
from collections.abc import Sequence
from typing import Any, NamedTuple

from aiohttp import ClientError as AiohttpClientError
from aiohttp import ClientSession, ClientTimeout
from helper_common.open_meteo_http import (
    FetchError,
    RatelimitError,
    RetryingSession,
    ratelimit_error,
)

from pv_ml_learner.config import OpenMeteoConfig, SiteConfig
from pv_ml_learner.storage import ForecastRow, WeatherHistoryRow

# FetchError and RatelimitError are re-exported so the daemon imports every
# error type this module raises from one place. ConfigurationError is not a
# FetchError and must be caught separately.
__all__ = [
    "ConfigurationError",
    "FetchError",
    "RatelimitError",
    "fetch_forecast_snapshot",
    "fetch_weather_history_ranges",
]

logger = logging.getLogger(__name__)

# Open-Meteo hourly variables requested from both endpoints.
_GHI = "shortwave_radiation"
_TEMP = "temperature_2m"
_WIND = "wind_speed_10m"
_RAIN = "precipitation"
_DIRECT = "direct_radiation"
_DIFFUSE = "diffuse_radiation"
_SNOWFALL = "snowfall"
_SNOW_DEPTH = "snow_depth"
_VARIABLES = (_GHI, _TEMP, _WIND, _RAIN, _DIRECT, _DIFFUSE, _SNOWFALL, _SNOW_DEPTH)

# Each value is labelled with the end of the hour it describes; keys are hour
# starts, matching Home Assistant long_term_statistics.start_ts.
_LABEL_TO_HOUR_START_S = -3600

# A year of hourly data for eight variables is under a megabyte, so a
# minute is generous even on a slow link. Retries apply per attempt.
_REQUEST_TIMEOUT = ClientTimeout(total=60)


class _Hour(NamedTuple):
    """One hourly label from a response, keyed by hour start.

    Values are None where Open-Meteo has no data for that hour.
    """

    hour_start: int
    ghi: float | None
    temp: float | None
    wind: float | None
    rain: float | None
    direct: float | None
    diffuse: float | None
    snowfall: float | None
    snow_depth: float | None


class ConfigurationError(Exception):
    """Raised when Open-Meteo rejects the configuration rather than the moment.

    Covers HTTP 400 with an Open-Meteo ``reason`` (for example an unknown
    ``weather_model``) and HTTP 401 or 403 (an invalid or unauthorised API
    key). Retrying does not help without changing the configuration, so this
    is deliberately not a ``FetchError``.
    """


def fetch_weather_history_ranges(
    *,
    api: OpenMeteoConfig,
    site: SiteConfig,
    ranges: Sequence[tuple[int, int]],
) -> list[WeatherHistoryRow]:
    """Fetch weather history from the Historical Forecast API, one request per range.

    All requests go through one ``RetryingSession``, so consecutive requests
    are spaced by ``REQUEST_SPACING_S``. The daemon uses this to fetch a long
    ingest window in chunks without sending them back to back.

    Args:
        api: Open-Meteo settings. ``historical_base_url``, ``weather_model``
            and ``api_key`` are used.
        site: Location to fetch weather for.
        ranges: ``(start_ts, end_ts)`` pairs of hour starts as UTC Unix
            timestamps, both inclusive, requested in the given order.

    Returns:
        ``WeatherHistoryRow`` instances keyed by hour start: each range's rows
        in ascending ``hour_utc`` order and limited to that range, ranges
        concatenated in request order. Hours without radiation or
        precipitation are dropped; any other missing variable becomes None.
        May be empty.

    Raises:
        RatelimitError: If Open-Meteo returns HTTP 429.
        ConfigurationError: If Open-Meteo rejects the request parameters
            (HTTP 400 with a ``reason``) or the API key (HTTP 401 or 403).
        FetchError: For any other HTTP error, a network failure or timeout, or
            a response body that is not the expected shape. Rows from ranges
            fetched before the failure are discarded.
    """
    requests: list[dict[str, str]] = []
    for start_ts, end_ts in ranges:
        params = _base_params(api, site)
        # The label for hour start H is H + 1 h, so the last day requested is
        # the day of end_ts + 1 h. Extra hours on either side are filtered out.
        params["start_date"] = _utc_date(start_ts)
        params["end_date"] = _utc_date(end_ts - _LABEL_TO_HOUR_START_S)
        requests.append(params)

    responses = asyncio.run(_get_hourly(f"{api.historical_base_url}/v1/forecast", requests))

    rows: list[WeatherHistoryRow] = []
    dropped = 0
    for (start_ts, end_ts), hourly in zip(ranges, responses, strict=True):
        for hour in hourly:
            if not start_ts <= hour.hour_start <= end_ts:
                continue
            # Radiation is the target's main driver and precipitation is stored
            # as NOT NULL, so an hour missing either is unusable for training.
            if hour.ghi is None or hour.rain is None:
                dropped += 1
                continue
            rows.append(
                WeatherHistoryRow(
                    hour_utc=hour.hour_start,
                    ghi_wm2=float(hour.ghi),
                    wind_ms=_optional(hour.wind),
                    temp_c=_optional(hour.temp),
                    rain_mm=float(hour.rain),
                    direct_wm2=_optional(hour.direct),
                    diffuse_wm2=_optional(hour.diffuse),
                    snowfall_cm=_optional(hour.snowfall),
                    snow_depth_m=_optional(hour.snow_depth),
                )
            )

    if dropped:
        logger.info(
            "Open-Meteo weather history: dropped %d hour(s) without radiation "
            "or precipitation.",
            dropped,
        )
    return rows


def fetch_forecast_snapshot(
    *,
    api: OpenMeteoConfig,
    site: SiteConfig,
    now: datetime | None = None,
) -> list[ForecastRow]:
    """Fetch a forecast snapshot from the Open-Meteo Forecast API.

    Args:
        api: Open-Meteo settings. ``base_url``, ``weather_model``,
            ``api_key`` and ``forecast_horizon_hours`` are used.
        site: Location to fetch weather for.
        now: Current time, used to find the current hour. Defaults to the
            system clock; tests pass a fixed value.

    Returns:
        ``ForecastRow`` instances in ascending ``step_ts`` order, keyed by hour
        start, from the current hour up to ``forecast_horizon_hours`` steps.
        Steps missing radiation, temperature, wind speed or precipitation are
        dropped, typically at the end of a weather model's range. A missing
        radiation split or snow variable becomes None. May be empty.

    Raises:
        RatelimitError: If Open-Meteo returns HTTP 429.
        ConfigurationError: If Open-Meteo rejects the request parameters
            (HTTP 400 with a ``reason``) or the API key (HTTP 401 or 403).
        FetchError: For any other HTTP error, a network failure or timeout, or
            a response body that is not the expected shape.
    """
    now_ts = int((now or datetime.now(tz=timezone.utc)).timestamp())
    first_step = now_ts - now_ts % 3600
    horizon = api.forecast_horizon_hours

    params = _base_params(api, site)
    # forecast_hours starts at the label of the current hour, which describes
    # the previous hour, so one extra step is needed to fill the horizon.
    params["forecast_hours"] = str(horizon + 1)

    [hourly] = asyncio.run(_get_hourly(f"{api.base_url}/v1/forecast", [params]))

    rows: list[ForecastRow] = []
    for hour in hourly:
        if not first_step <= hour.hour_start < first_step + horizon * 3600:
            continue
        if hour.ghi is None or hour.temp is None or hour.wind is None or hour.rain is None:
            continue
        rows.append(
            ForecastRow(
                step_ts=hour.hour_start,
                ghi_wm2=float(hour.ghi),
                temp_c=float(hour.temp),
                wind_ms=float(hour.wind),
                rain_mm=float(hour.rain),
                direct_wm2=_optional(hour.direct),
                diffuse_wm2=_optional(hour.diffuse),
                snowfall_cm=_optional(hour.snowfall),
                snow_depth_m=_optional(hour.snow_depth),
            )
        )
    logger.debug("Fetched %d Open-Meteo forecast steps.", len(rows))
    return rows


def _base_params(api: OpenMeteoConfig, site: SiteConfig) -> dict[str, str]:
    """Return the query parameters shared by both endpoints."""
    params = {
        "latitude": str(site.latitude),
        "longitude": str(site.longitude),
        "hourly": ",".join(_VARIABLES),
        "timezone": "UTC",
        "wind_speed_unit": "ms",
    }
    # Omitting models lets Open-Meteo choose per location (best_match), and
    # omitting apikey selects the free public endpoint.
    if api.weather_model is not None:
        params["models"] = api.weather_model
    if api.api_key is not None:
        params["apikey"] = api.api_key
    return params


def _optional(value: Any) -> float | None:
    """Return ``value`` as a float, or None when Open-Meteo reported null."""
    return None if value is None else float(value)


async def _get_hourly(url: str, requests: Sequence[dict[str, str]]) -> list[list[_Hour]]:
    """Send one request per parameter set through one session.

    Sharing the ``RetryingSession`` spaces consecutive requests by
    ``REQUEST_SPACING_S``. Requests are sent in order; the first failure stops
    the sequence.

    Args:
        url: Absolute endpoint URL.
        requests: Query parameters, one dict per request.

    Returns:
        For each request, one ``_Hour`` per hourly label, in response order.

    Raises:
        RatelimitError: On HTTP 429.
        ConfigurationError: On HTTP 400 with a ``reason``, 401 or 403.
        FetchError: On any other error status, a network failure or timeout
            after retries, or an unexpected body.
    """
    results: list[list[_Hour]] = []
    try:
        async with ClientSession(timeout=_REQUEST_TIMEOUT) as http:
            session = RetryingSession(http)
            for params in requests:
                response = await session.request("GET", url, params=params)
                try:
                    status = response.status
                    text = await response.text()
                finally:
                    response.release()
                if status >= 400:
                    raise _status_error(status, text)
                results.append(_parse_hourly(text))
    except AiohttpClientError as exc:
        raise FetchError(f"Open-Meteo request failed: {exc!r}") from exc
    except TimeoutError as exc:
        # A total-request timeout raises the builtin TimeoutError, which is not
        # an aiohttp.ClientError. It surfaces here once its retries run out.
        raise FetchError(f"Open-Meteo request timed out: {exc!r}") from exc
    return results


def _status_error(status: int, text: str) -> Exception:
    """Map an Open-Meteo error response to the error type the caller raises."""
    reason = _error_reason(text)
    detail = f"HTTP {status}: {reason or text[:200]}"
    if status == 429:
        return ratelimit_error(f"Open-Meteo rate limit exceeded ({detail})")
    if status in (401, 403):
        return ConfigurationError(f"Open-Meteo rejected the API key ({detail})")
    if status == 400 and reason:
        return ConfigurationError(f"Open-Meteo rejected the request ({detail})")
    return FetchError(f"Open-Meteo returned {detail}")


def _error_reason(text: str) -> str | None:
    """Return the ``reason`` field of an Open-Meteo error body, if present."""
    try:
        body = json.loads(text)
    except ValueError:
        return None
    if isinstance(body, dict) and isinstance(body.get("reason"), str):
        return body["reason"]
    return None


def _parse_hourly(text: str) -> list[_Hour]:
    """Parse a successful response body into hour-start keyed values."""
    try:
        hourly = json.loads(text)["hourly"]
        # Read every series up front so a missing variable fails even when
        # the response has no hours.
        ghi, temp, wind, rain, direct, diffuse, snowfall, snow_depth = (
            hourly[name] for name in _VARIABLES
        )
        return [
            _Hour(
                hour_start=_label_ts(label) + _LABEL_TO_HOUR_START_S,
                ghi=ghi[index],
                temp=temp[index],
                wind=wind[index],
                rain=rain[index],
                direct=direct[index],
                diffuse=diffuse[index],
                snowfall=snowfall[index],
                snow_depth=snow_depth[index],
            )
            for index, label in enumerate(hourly["time"])
        ]
    except (ValueError, KeyError, IndexError, TypeError) as exc:
        raise FetchError(f"Open-Meteo response is not the expected shape: {exc!r}") from exc


def _label_ts(label: str) -> int:
    """Convert an Open-Meteo ISO 8601 label such as ``2026-06-01T09:00`` to UTC."""
    return calendar.timegm(datetime.fromisoformat(label).timetuple())


def _utc_date(ts: int) -> str:
    """Return the UTC calendar date of ``ts`` as ``YYYY-MM-DD``."""
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%d")
