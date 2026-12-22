"""backtest_weather_baseload.py: compare the weather-dependent base load forecast with the same-hour average.

Runs a rolling-origin backtest on a Home Assistant recorder database. For each
forecast origin in the test period it fits both forecasts on history before
the origin only, forecasts the next ``--horizon`` hours, and compares them with
the load that actually occurred:

- ``weather``: the ``baseload_weather`` model with the helper's configuration;
- ``same-hour``: the homeassistant_db helper's same-hour-of-day average, with
  ``--baseline-lookback-days`` and ``--baseline-decay``.

Both use the entities of the weather helper's configuration. The temperatures
the weather model gets for the horizon depend on ``--forecast-temps``:

- ``recorded`` (default): the temperatures that were actually recorded. The
  recorder holds no archive of past forecasts, so this is an upper bound on
  what the live helper achieves; forecast error adds to it.
- ``archived-day1``: Open-Meteo's previous-runs archive, per valid hour the
  run issued about 24 hours earlier. For horizons up to 24 hours it uses only
  runs issued before the origin, but a mix of runs, not the single forecast
  the live helper had: a fixed-lead proxy. Horizons above 24 hours are
  rejected.
- ``archived``: the archive's latest run per valid hour. It can use runs
  issued after the origin, so it is optimistic.

In the archived modes an origin is skipped (and counted) unless the archive
has a finite value for every hour from the origin through the horizon end.
Scoring always uses the recorded temperatures. The archive only reaches a
limited number of days back.

This is a local analysis tool. It reads the database (SQLite is opened
read-only) and the configuration file, and prints a report; it publishes
nothing and needs no MQTT broker.

Usage::

    uv run python scripts/backtest_weather_baseload.py \\
        --config baseload-weather.yaml --test-days 28 --origin-hour 23 \\
        --end 2026-11-30 --forecast-temps archived-day1 --curvature-max-per-k 0.1

``--end`` pins the evaluation window to scored hours before local midnight at
the start of that date, so a run can be repeated; without it the window ends
at the current hour.
"""

from __future__ import annotations

import argparse
import math
import statistics
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import httpx
import yaml

from baseload_ha_db.forecast import build_forecast as same_hour_forecast
from baseload_weather.config import WeatherBaseloadConfig
from baseload_weather.model import ModelError, build_forecast, history_window, training_targets
from baseload_weather.recorder import RecorderHistory, fetch_history

_H = 3600
ARCHIVE_URL = "https://previous-runs-api.open-meteo.com/v1/forecast"
ARCHIVE_FIELDS = {"archived": "temperature_2m", "archived-day1": "temperature_2m_previous_day1"}
BANDS = (("below 0 C", None, 0.0), ("0 to 4 C", 0.0, 4.0), ("above 4 C", 4.0, None))
"""Temperature bands of the summary: (name, lower bound inclusive, upper bound).

A band holds origins whose recorded mean temperature over the scored hours
is at or above the lower bound and below the upper bound, except the middle
band, which includes 4.0, so "above 4 C" is strictly above.
"""


@dataclass(frozen=True)
class OriginResult:
    """Outcome of one forecast origin.

    Attributes:
        origin: Forecast start (UTC).
        hours: Hours in the horizon with a complete actual reading.
        actual_kwh: Actual load summed over those hours.
        weather_kwh: Weather forecast summed over those hours.
        same_hour_kwh: Same-hour forecast summed over those hours.
        weather_hourly_mae: Mean absolute hourly error of the weather forecast.
        same_hour_hourly_mae: Mean absolute hourly error of the same-hour forecast.
        temp_change_c: Mean temperature of the horizon minus that of the
            preceding 24 hours, each over the hours with a recorded value;
            large values mark weather changes. ``None`` when either window
            has no recorded temperature.
        mean_temp_c: Recorded mean temperature over the scored hours that
            have a recorded value; ``None`` when none has.
        t_base_c: Balance temperature the weather model selected.
        curvature_per_k: Curvature the weather model selected.
    """

    origin: datetime
    hours: int
    actual_kwh: float
    weather_kwh: float
    same_hour_kwh: float
    weather_hourly_mae: float
    same_hour_hourly_mae: float
    temp_change_c: float | None
    mean_temp_c: float | None = None
    t_base_c: float | None = None
    curvature_per_k: float | None = None


def _origins(last_end: datetime, test_days: int, origin_hour: int, horizon_hours: int) -> list[datetime]:
    """Daily origins at ``origin_hour`` UTC.

    The last origin is the latest one whose horizon endpoint (origin plus
    ``horizon_hours``, the hour the model needs a temperature for) is at or
    before ``last_end``; its scored hours then end at that endpoint.

    Args:
        last_end: Latest allowed horizon endpoint (UTC).
        test_days: Number of origins.
        origin_hour: UTC hour of every origin.
        horizon_hours: Hours per horizon.

    Returns:
        The origins in chronological order.
    """
    last = last_end.replace(hour=origin_hour, minute=0, second=0, microsecond=0)
    while last + timedelta(hours=horizon_hours) > last_end:
        last -= timedelta(days=1)
    return [last - timedelta(days=i) for i in range(test_days - 1, -1, -1)]


def cutoff(end_date: date, timezone: str) -> datetime:
    """Local midnight at the start of ``end_date``, in UTC.

    Args:
        end_date: First local date not scored.
        timezone: IANA time zone of the site.

    Returns:
        The exclusive end of the scored hours (UTC).
    """
    return datetime.combine(end_date, time(0), tzinfo=ZoneInfo(timezone)).astimezone(UTC)


def parse_archive(payload: Any, field: str) -> dict[int, float]:
    """Finite hourly values of one field of an Open-Meteo previous-runs response.

    Args:
        payload: The decoded JSON response (``timezone=UTC``).
        field: ``temperature_2m`` or ``temperature_2m_previous_day1``.

    Returns:
        Degrees Celsius by UTC epoch second of the hour; null and non-finite
        values are left out.

    Raises:
        ValueError: If the response lacks the hourly arrays.
    """
    try:
        hourly = payload["hourly"]
        times, values = hourly["time"], hourly[field]
    except (KeyError, TypeError) as exc:
        raise ValueError(f"archive response has no hourly {field}") from exc
    out: dict[int, float] = {}
    for stamp, value in zip(times, values, strict=True):
        if value is None or not math.isfinite(value):
            continue
        ts = int(datetime.strptime(stamp, "%Y-%m-%dT%H:%M").replace(tzinfo=UTC).timestamp())
        out[ts] = float(value)
    return out


def fetch_archive(latitude: float, longitude: float, past_days: int, field: str, url: str = ARCHIVE_URL) -> dict[int, float]:
    """Fetch one archived temperature series for the site.

    Args:
        latitude: Site latitude.
        longitude: Site longitude.
        past_days: Days back from today the archive must cover.
        field: The series to return (see ``parse_archive``).
        url: The previous-runs API endpoint.

    Returns:
        Hourly degrees Celsius by UTC epoch second.
    """
    params = {
        "latitude": latitude,
        "longitude": longitude,
        "hourly": "temperature_2m,temperature_2m_previous_day1",
        "past_days": past_days,
        "forecast_days": 1,
        "timezone": "UTC",
    }
    response = httpx.get(url, params=params, timeout=60.0)
    response.raise_for_status()
    return parse_archive(response.json(), field)


def forecast_input(
    recorded: dict[int, float], archive: dict[int, float], origin_ts: int, end_ts: int
) -> dict[int, float] | None:
    """Temperatures handed to the model as its forecast in an archived mode.

    Recorded values for the 24 hours before the origin, archived values from
    the origin through ``end_ts`` inclusive. No recorded value at or after
    the origin is used.

    Args:
        recorded: Recorded hourly temperatures.
        archive: Archived hourly temperatures.
        origin_ts: Forecast start (UTC epoch second).
        end_ts: Horizon endpoint (inclusive).

    Returns:
        The temperatures, or ``None`` when the archive lacks any hour from the
        origin through the endpoint.
    """
    hours = range(origin_ts, end_ts + _H, _H)
    if any(ts not in archive for ts in hours):
        return None
    temps = {ts: v for ts, v in recorded.items() if origin_ts - 24 * _H <= ts < origin_ts}
    temps.update({ts: archive[ts] for ts in hours})
    return temps


def band(mean_temp_c: float | None) -> str | None:
    """Name of the temperature band of a recorded mean, or ``None`` when unknown."""
    if mean_temp_c is None:
        return None
    if mean_temp_c < 0.0:
        return BANDS[0][0]
    if mean_temp_c <= 4.0:
        return BANDS[1][0]
    return BANDS[2][0]


def _baseline_since(origin: datetime, lookback_days: int) -> int:
    """Start of the same-hour baseline's history, as the live helper computes it.

    The homeassistant_db helper starts its window at midnight UTC
    ``lookback_days`` before the current time.
    """
    start = (origin - timedelta(days=lookback_days)).replace(hour=0, minute=0, second=0, microsecond=0)
    return int(start.timestamp())


def _as_readings(series: dict[int, float], before: int, since: int) -> list[dict[str, Any]]:
    """Convert hourly kWh to the homeassistant_db helper's reading format."""
    return [
        {"start": datetime.fromtimestamp(ts, UTC).isoformat(), "mean": v}
        for ts, v in sorted(series.items())
        if since <= ts < before
    ]


def evaluate_origin(
    weather_history: RecorderHistory,
    baseline_history: RecorderHistory,
    scoring: RecorderHistory,
    config: WeatherBaseloadConfig,
    origin: datetime,
    horizon_hours: int,
    baseline_lookback_days: int,
    baseline_decay: float,
    forecast_temps: dict[int, float] | None = None,
) -> OriginResult | None:
    """Forecast from ``origin`` with both methods and score them.

    Each method gets its own history, read up to the origin over its own
    window, because the recorder's outlier filter works over the whole read:
    sharing one read would let one method's window decide which hours the
    other keeps.

    Args:
        weather_history: Recorder history for the weather model, from its
            smoothing warm-up start to the origin.
        baseline_history: Recorder history for the same-hour baseline, from
            midnight UTC ``baseline_lookback_days`` before the origin to the
            origin.
        scoring: Actual load and recorded temperatures from 24 hours before
            the origin through the horizon end.
        config: The weather helper's configuration.
        origin: Forecast start (UTC, hour aligned).
        horizon_hours: Hours to forecast and score.
        baseline_lookback_days: Lookback of the same-hour baseline.
        baseline_decay: Recency decay of the same-hour baseline.
        forecast_temps: Temperatures for the model's forecast input in an
            archived mode (see ``forecast_input``); ``None`` uses the recorded
            temperatures.

    Returns:
        The scores, or ``None`` when the weather model cannot fit or no hour
        of the horizon has a complete actual reading.
    """
    origin_ts = int(origin.timestamp())
    end_ts = origin_ts + horizon_hours * _H
    sum_ids = [e.entity_id for e in config.homeassistant.sum_entities]
    sub_ids = [e.entity_id for e in config.homeassistant.subtract_entities]

    past_energy = {
        eid: {ts: v for ts, v in hours.items() if ts < origin_ts}
        for eid, hours in weather_history.energy.items()
    }
    past_temps = {ts: v for ts, v in weather_history.temperature_c.items() if ts < origin_ts}
    future_temps = (
        {ts: v for ts, v in scoring.temperature_c.items() if origin_ts - 24 * _H <= ts <= end_ts}
        if forecast_temps is None
        else forecast_temps
    )
    try:
        weather = build_forecast(
            energy=past_energy,
            temperature_recorder=past_temps,
            temperature_forecast=future_temps,
            sum_ids=sum_ids,
            subtract_ids=sub_ids,
            config=config.model,
            start=origin,
            horizon_hours=horizon_hours,
        )
    except ModelError:
        return None
    weather_kw = {int(datetime.fromisoformat(p["ts"]).timestamp()): p["kw"] for p in weather.points}

    since = _baseline_since(origin, baseline_lookback_days)
    baseline = same_hour_forecast(
        sum_readings={e: _as_readings(baseline_history.energy.get(e, {}), origin_ts, since) for e in sum_ids},
        subtract_readings={
            e: _as_readings(baseline_history.energy.get(e, {}), origin_ts, since) for e in sub_ids
        },
        now=origin,
        horizon_hours=horizon_hours,
        lookback_days=baseline_lookback_days,
        lookback_decay=baseline_decay,
    )
    baseline_kw = {int(datetime.fromisoformat(s["ts"]).timestamp()): s["kw"] for s in baseline}

    actual = training_targets(scoring.energy, sum_ids, sub_ids)
    hours = [ts for ts in range(origin_ts, end_ts, _H) if ts in actual]
    if not hours:
        return None
    before = [v for ts, v in scoring.temperature_c.items() if origin_ts - 24 * _H <= ts < origin_ts]
    during = [v for ts, v in scoring.temperature_c.items() if origin_ts <= ts < end_ts]
    change = statistics.fmean(during) - statistics.fmean(before) if before and during else None
    scored_temps = [scoring.temperature_c[h] for h in hours if h in scoring.temperature_c]
    return OriginResult(
        origin=origin,
        hours=len(hours),
        actual_kwh=sum(actual[h] for h in hours),
        weather_kwh=sum(weather_kw[h] for h in hours),
        same_hour_kwh=sum(baseline_kw[h] for h in hours),
        weather_hourly_mae=statistics.fmean(abs(weather_kw[h] - actual[h]) for h in hours),
        same_hour_hourly_mae=statistics.fmean(abs(baseline_kw[h] - actual[h]) for h in hours),
        temp_change_c=change,
        mean_temp_c=statistics.fmean(scored_temps) if scored_temps else None,
        t_base_c=weather.stats.get("t_base_c"),
        curvature_per_k=weather.stats.get("curvature_per_k"),
    )


def _fmt(value: float | None, spec: str) -> str:
    return "n/a" if value is None else format(value, spec)


def summarise(results: list[OriginResult], swing_c: float) -> str:
    """Render the per-origin table and the summary.

    Bias is the mean over origins of forecast minus actual energy over the
    scored hours: positive means over-forecast.

    Args:
        results: Scored origins in chronological order.
        swing_c: Absolute temperature change in degrees Celsius from which an
            origin counts as a weather swing. Origins without a known change
            are never counted as swings.

    Returns:
        The report as plain text.
    """
    lines = [
        f"{'origin (UTC)':<17} {'h':>3} {'actual':>8} {'weather':>8} {'same-hr':>8} "
        f"{'|err| w':>8} {'|err| s':>8} {'dT':>6} {'Tmean':>6} {'T_base':>6} {'k':>6}"
    ]
    for r in results:
        lines.append(
            f"{r.origin:%Y-%m-%d %H:%M} {r.hours:>3} {r.actual_kwh:>8.1f} {r.weather_kwh:>8.1f} "
            f"{r.same_hour_kwh:>8.1f} {abs(r.weather_kwh - r.actual_kwh):>8.1f} "
            f"{abs(r.same_hour_kwh - r.actual_kwh):>8.1f} "
            f"{_fmt(r.temp_change_c, '+.1f'):>6} {_fmt(r.mean_temp_c, '+.1f'):>6} "
            f"{_fmt(r.t_base_c, '.1f'):>6} {_fmt(r.curvature_per_k, '.3f'):>6}"
        )

    def block(name: str, rows: list[OriginResult]) -> list[str]:
        if not rows:
            return [f"{name}: no origins"]
        w = statistics.fmean(abs(r.weather_kwh - r.actual_kwh) for r in rows)
        s = statistics.fmean(abs(r.same_hour_kwh - r.actual_kwh) for r in rows)
        wh = statistics.fmean(r.weather_hourly_mae for r in rows)
        sh = statistics.fmean(r.same_hour_hourly_mae for r in rows)
        wb = statistics.fmean(r.weather_kwh - r.actual_kwh for r in rows)
        sb = statistics.fmean(r.same_hour_kwh - r.actual_kwh for r in rows)
        return [
            f"{name} ({len(rows)} origins): horizon-energy MAE weather {w:.2f} kWh, "
            f"same-hour {s:.2f} kWh; hourly MAE weather {wh:.3f}, same-hour {sh:.3f} kWh; "
            f"bias weather {wb:+.2f}, same-hour {sb:+.2f} kWh"
        ]

    swings = [r for r in results if r.temp_change_c is not None and abs(r.temp_change_c) >= swing_c]
    lines += ["", *block("All", results), *block(f"|dT| >= {swing_c:g} C", swings)]
    for name, _, _ in BANDS:
        lines += block(f"Mean {name}", [r for r in results if band(r.mean_temp_c) == name])
    unbanded = sum(1 for r in results if r.mean_temp_c is None)
    if unbanded:
        lines.append(f"Origins without a recorded temperature in their scored hours: {unbanded}")
    return "\n".join(lines)


def scoring_history(
    config: WeatherBaseloadConfig,
    origins: list[datetime],
    horizon_hours: int,
    fetch: Callable[..., RecorderHistory],
) -> RecorderHistory:
    """Actual load and recorded temperatures for scoring all origins.

    Energy is read from 24 hours before the first origin up to the last
    horizon endpoint, exclusive, so no reading at or after the endpoint
    (which may lie at the ``--end`` cutoff) takes part in the recorder's
    outlier filter. The endpoint's temperature, which the model needs, is
    read separately and only its temperature is kept.

    Args:
        config: The weather helper's configuration.
        origins: Forecast origins in chronological order.
        horizon_hours: Hours per horizon.
        fetch: ``recorder.fetch_history`` or a stand-in.

    Returns:
        The scoring history.
    """
    endpoint = int(origins[-1].timestamp()) + horizon_hours * _H
    scoring = fetch(config.homeassistant, start_ts=int(origins[0].timestamp()) - 24 * _H, end_ts=endpoint)
    tail = fetch(config.homeassistant, start_ts=endpoint, end_ts=endpoint + _H)
    scoring.temperature_c.update({ts: v for ts, v in tail.temperature_c.items() if ts == endpoint})
    return scoring


def run_origins(
    config: WeatherBaseloadConfig,
    origins: list[datetime],
    horizon_hours: int,
    baseline_lookback_days: int,
    baseline_decay: float,
    archive: dict[int, float] | None,
    fetch: Callable[..., RecorderHistory],
) -> tuple[list[OriginResult], int, int]:
    """Evaluate every origin.

    Args:
        config: The weather helper's configuration.
        origins: Forecast origins in chronological order.
        horizon_hours: Hours per horizon.
        baseline_lookback_days: Lookback of the same-hour baseline.
        baseline_decay: Recency decay of the same-hour baseline.
        archive: Archived temperatures in an archived mode, else ``None``.
        fetch: ``recorder.fetch_history`` or a stand-in.

    Returns:
        The scored origins, the number skipped for an incomplete archive, and
        the number without a fit or without actual readings.
    """
    scoring = scoring_history(config, origins, horizon_hours, fetch)
    results: list[OriginResult] = []
    incomplete = failed = 0
    for origin in origins:
        origin_ts = int(origin.timestamp())
        forecast_temps = None
        if archive is not None:
            forecast_temps = forecast_input(
                scoring.temperature_c, archive, origin_ts, origin_ts + horizon_hours * _H
            )
            if forecast_temps is None:
                incomplete += 1
                continue
        # Read each origin's history separately, and separately per method:
        # the recorder's outlier filter works over the whole requested period,
        # so a shared read would let later load, or the other method's window,
        # decide which hours survive.
        grid_start, _ = history_window(origin, config.model)
        weather_history = fetch(config.homeassistant, start_ts=grid_start, end_ts=origin_ts)
        baseline_history = fetch(
            config.homeassistant, start_ts=_baseline_since(origin, baseline_lookback_days), end_ts=origin_ts
        )
        result = evaluate_origin(
            weather_history, baseline_history, scoring, config, origin, horizon_hours,
            baseline_lookback_days, baseline_decay, forecast_temps,
        )
        if result is None:
            failed += 1
        else:
            results.append(result)
    return results, incomplete, failed


def main(argv: Sequence[str] | None = None) -> int:
    """Parse arguments, run the backtest and print the report.

    Returns:
        The process exit status (0 on success; argument errors exit through
        ``argparse``).
    """
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--config", required=True, type=Path, help="baseload_weather config.yaml")
    parser.add_argument("--db-url", help="Override homeassistant.db_url from the config")
    parser.add_argument("--test-days", type=int, default=28)
    parser.add_argument("--horizon", type=int, default=24, help="Hours scored per origin")
    parser.add_argument("--origin-hour", type=int, default=22, help="UTC hour of each origin")
    parser.add_argument("--end", type=date.fromisoformat, help="First local date not scored (YYYY-MM-DD)")
    parser.add_argument(
        "--forecast-temps", choices=["recorded", *ARCHIVE_FIELDS], default="recorded",
        help="Temperatures the weather model gets for the horizon",
    )
    parser.add_argument("--archive-url", default=ARCHIVE_URL, help="Open-Meteo previous-runs endpoint")
    parser.add_argument(
        "--curvature-max-per-k", type=float, help="Override model.curvature_max_per_k from the config"
    )
    parser.add_argument("--baseline-lookback-days", type=int, default=14)
    parser.add_argument("--baseline-decay", type=float, default=1.0)
    parser.add_argument("--swing", type=float, default=3.0, help="|dT| threshold in degrees C")
    args = parser.parse_args(argv)
    if args.test_days < 1:
        parser.error("--test-days must be at least 1")
    if args.horizon < 1:
        parser.error("--horizon must be at least 1")
    if not 0 <= args.origin_hour <= 23:
        parser.error("--origin-hour must be between 0 and 23")
    if args.baseline_lookback_days < 1:
        parser.error("--baseline-lookback-days must be at least 1")
    if args.baseline_decay < 1.0:
        parser.error("--baseline-decay must be at least 1.0")
    if args.forecast_temps == "archived-day1" and args.horizon > 24:
        parser.error("--forecast-temps archived-day1 needs --horizon of at most 24")

    raw = yaml.safe_load(args.config.read_text())
    if args.db_url:
        raw.setdefault("homeassistant", {})["db_url"] = args.db_url
    if args.curvature_max_per_k is not None:
        raw.setdefault("model", {})["curvature_max_per_k"] = args.curvature_max_per_k
    config = WeatherBaseloadConfig.model_validate(raw)

    if args.end is not None:
        last_end = cutoff(args.end, config.model.timezone)
    else:
        # The current hour has no complete recorder statistics yet.
        last_end = datetime.now(UTC).replace(minute=0, second=0, microsecond=0) - timedelta(hours=1)
    origins = _origins(last_end, args.test_days, args.origin_hour, args.horizon)
    archive: dict[int, float] | None = None
    if args.forecast_temps != "recorded":
        days_back = (datetime.now(UTC).date() - origins[0].date()).days + 1
        archive = fetch_archive(
            config.weather_forecast.latitude, config.weather_forecast.longitude, days_back,
            ARCHIVE_FIELDS[args.forecast_temps], args.archive_url,
        )
    results, incomplete, failed = run_origins(
        config, origins, args.horizon, args.baseline_lookback_days, args.baseline_decay, archive, fetch_history
    )
    proxy = "" if args.forecast_temps == "recorded" else " (fixed-lead archive proxy)"
    print(
        f"forecast temperatures: {args.forecast_temps}{proxy}; curvature cap "
        f"{config.model.curvature_max_per_k:g}/K; origin hour {args.origin_hour} UTC; horizon "
        f"{args.horizon} h; last horizon end {last_end:%Y-%m-%d %H:%M} UTC; origins {len(origins)}, "
        f"scored {len(results)}, archive incomplete {incomplete}, no fit or no actuals {failed}"
    )
    print(summarise(results, args.swing))
    return 0


if __name__ == "__main__":
    sys.exit(main())
