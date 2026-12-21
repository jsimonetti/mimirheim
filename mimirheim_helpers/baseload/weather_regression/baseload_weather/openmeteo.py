"""Open-Meteo hourly temperature forecast client.

Fetches ``temperature_2m`` in degrees Celsius for an hour-aligned UTC window
from the Open-Meteo forecast API. The window starts 24 hours before the
forecast start so the model's temperature smoothing can bridge the lag
between the last recorder statistics row and the present.

The request goes through ``helper_common.open_meteo_http.RetryingSession``,
which retries HTTP 502, 503 and 504, connection errors and timeouts with
exponential back-off. HTTP 429 is not retried; it raises ``RatelimitError``
with a reset time, which the daemon turns into a suppressed retry window. The
async request is driven with ``asyncio.run``, so callers stay synchronous.

This module does no modelling and no caching.
"""

from __future__ import annotations

import asyncio
import json
import math
from datetime import UTC, datetime, timedelta

from aiohttp import ClientError as AiohttpClientError
from aiohttp import ClientSession, ClientTimeout
from helper_common.open_meteo_http import (
    FetchError,
    RatelimitError,
    RetryingSession,
    ratelimit_error,
)

from baseload_weather.config import WeatherForecastConfig

# FetchError and RatelimitError are re-exported so the daemon imports every
# error type this module raises from one place.
__all__ = ["FetchError", "RatelimitError", "fetch_hourly_temperature"]

LAG_WINDOW = timedelta(hours=24)
"""Hours requested before the forecast start, to bridge recorder lag."""

_HOUR = timedelta(hours=1)
_TIME_FORMAT = "%Y-%m-%dT%H:%M"


def fetch_hourly_temperature(
    config: WeatherForecastConfig,
    *,
    start: datetime,
    end: datetime,
) -> dict[int, float]:
    """Fetch hourly outdoor temperatures for ``[start - 24 h, end]``.

    Args:
        config: Location, endpoint and timeout settings.
        start: First forecast hour (UTC, timezone-aware, hour aligned).
        end: Last forecast hour, inclusive (UTC, timezone-aware, hour
            aligned, not before ``start``).

    Returns:
        Temperature in degrees Celsius keyed by the UTC epoch second of each
        hour's start. Every hour in ``[start, end]`` is present; hours in the
        24-hour lag window are present when the API returned a value.

    Raises:
        ValueError: If ``start`` or ``end`` is naive, not hour aligned, or
            ``end`` is before ``start``.
        RatelimitError: On HTTP 429.
        FetchError: On any other HTTP or transport failure after retries, a
            malformed body, or a response that does not cover every hour in
            ``[start, end]``.
    """
    for name, value in (("start", start), ("end", end)):
        if value.tzinfo is None:
            raise ValueError(f"{name} must be timezone-aware")
        if value.minute or value.second or value.microsecond:
            raise ValueError(f"{name} must be hour aligned")
    if end < start:
        raise ValueError("end must not be before start")

    first = (start - LAG_WINDOW).astimezone(UTC)
    params = {
        "latitude": str(config.latitude),
        "longitude": str(config.longitude),
        "hourly": "temperature_2m",
        "temperature_unit": "celsius",
        "timezone": "UTC",
        "start_hour": first.strftime(_TIME_FORMAT),
        "end_hour": end.astimezone(UTC).strftime(_TIME_FORMAT),
    }
    url = f"{config.base_url.rstrip('/')}/v1/forecast"

    text = asyncio.run(_get(url, params, timeout_s=config.timeout_s))
    temperatures = _parse(text)
    missing = [
        h
        for h in _hours(start.astimezone(UTC), end.astimezone(UTC))
        if int(h.timestamp()) not in temperatures
    ]
    if missing:
        raise FetchError(
            f"Temperature forecast does not cover {len(missing)} hour(s) of the "
            f"horizon, first missing {missing[0].strftime(_TIME_FORMAT)} UTC."
        )
    return temperatures


async def _get(url: str, params: dict[str, str], *, timeout_s: float) -> str:
    """Send the GET through a ``RetryingSession`` and return the body text.

    Raises:
        RatelimitError: On HTTP 429.
        FetchError: On any other error status, or a connection failure or
            timeout once the session's retries are used up.
    """
    try:
        async with ClientSession(timeout=ClientTimeout(total=timeout_s)) as http:
            response = await RetryingSession(http).request("GET", url, params=params)
            try:
                status = response.status
                # Replace undecodable bytes so a garbled body cannot raise
                # here: a 429 must still suppress triggers, and any other body
                # then fails JSON parsing as a FetchError.
                text = await response.text(errors="replace")
            finally:
                response.release()
    except AiohttpClientError as exc:
        raise FetchError(f"Open-Meteo request failed: {exc!r}") from exc
    except TimeoutError as exc:
        # A total-request timeout raises the builtin TimeoutError, which is not
        # an aiohttp.ClientError.
        raise FetchError(f"Open-Meteo request timed out after {timeout_s} s.") from exc
    if status == 429:
        raise ratelimit_error(f"Open-Meteo rate limit (HTTP 429): {_reason(text)}")
    if status != 200:
        raise FetchError(f"Open-Meteo returned HTTP {status}: {_reason(text)}")
    return text


def _reason(text: str) -> str:
    """Return Open-Meteo's ``reason`` field from an error body, or the raw body."""
    try:
        body = json.loads(text)
    except ValueError:
        return text[:200] or "no reason given"
    if isinstance(body, dict) and isinstance(body.get("reason"), str):
        return body["reason"]
    return text[:200] or "no reason given"


def _parse(text: str) -> dict[int, float]:
    """Turn an Open-Meteo hourly body into ``{utc_epoch_hour: celsius}``.

    Null values are skipped; any structural problem raises ``FetchError``.
    """
    try:
        payload = json.loads(text)
    except ValueError as exc:
        raise FetchError("Open-Meteo returned a body that is not JSON.") from exc
    try:
        hourly = payload["hourly"]
        times = hourly["time"]
        values = hourly["temperature_2m"]
    except (KeyError, TypeError) as exc:
        raise FetchError("Open-Meteo body lacks hourly.time / hourly.temperature_2m.") from exc
    if not isinstance(times, list) or not isinstance(values, list) or len(times) != len(values):
        raise FetchError("Open-Meteo hourly arrays are missing or of unequal length.")
    result: dict[int, float] = {}
    for stamp, value in zip(times, values, strict=True):
        if value is None:
            continue
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
            raise FetchError(f"Open-Meteo temperature {value!r} is not a finite number.")
        try:
            hour = datetime.strptime(stamp, _TIME_FORMAT).replace(tzinfo=UTC)
        except (TypeError, ValueError) as exc:
            raise FetchError(f"Open-Meteo time {stamp!r} is not in {_TIME_FORMAT} form.") from exc
        result[int(hour.timestamp())] = float(value)
    return result


def _hours(start: datetime, end: datetime) -> list[datetime]:
    """Return every hour from ``start`` to ``end`` inclusive."""
    count = int((end - start) / _HOUR) + 1
    return [start + i * _HOUR for i in range(count)]
