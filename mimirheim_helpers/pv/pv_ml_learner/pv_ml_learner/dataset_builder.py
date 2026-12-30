"""Joins weather history and PV actuals into a unified training dataset.

This module provides the ``build_training_rows`` function, which performs an
inner join between hourly weather history and PV production actuals, applies
exclusion rules (night, negative actuals), and computes calendar features for
use in XGBoost training.

It does not read from the database, fetch data from external sources, or write
files.  Callers must supply already-fetched ``WeatherHistoryRow`` and
``PvActualRow`` lists.  Forecast snapshots are not used during training.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass

from pv_ml_learner.storage import PvActualRow, WeatherHistoryRow

logger = logging.getLogger(__name__)

# Hours with weather-history GHI at or below this threshold are treated as
# night-time and excluded from training.  A model trained on night-time zeros
# would learn a trivial pattern that dominates daytime predictions.
# Night is decided by radiation and not by the clock, see
# mimirheim_helpers/docs/adr/0006-pv-forecast-learned-from-own-production.md.
_NIGHT_GHI_THRESHOLD_WM2 = 5.0


@dataclass
class TrainingRow:
    """One hour of joined, filtered training data.

    Attributes:
        hour_utc: Unix timestamp (seconds) of the start of the hour in UTC.
        ghi_wm2: Global horizontal irradiance from weather history (W/m²).
        wind_ms: Wind speed in m/s from weather history.  ``None`` when the
            weather model did not report this variable for the hour.
        temp_c: Air temperature in °C from weather history.  ``None`` when the
            weather model did not report this variable for the hour.
        rain_mm: Precipitation in mm from weather history.  Always ``0.0`` or
            positive.
        direct_wm2: Direct (beam) radiation on a horizontal plane in W/m².
            ``None`` when the weather model did not report it.
        diffuse_wm2: Diffuse radiation in W/m².  ``None`` when the weather
            model did not report it.
        snowfall_cm: Snowfall over the hour in cm.  ``None`` when the weather
            model did not report it.
        snow_depth_m: Snow depth at the end of the hour in m.  ``None`` when
            the weather model did not report it.
        month: UTC month component, 1–12.
        week_nr: ISO week number, 1–53.
        kwh_actual: Measured PV production for the hour in kWh.
    """

    hour_utc: int
    ghi_wm2: float
    wind_ms: float | None
    temp_c: float | None
    rain_mm: float
    direct_wm2: float | None
    diffuse_wm2: float | None
    snowfall_cm: float | None
    snow_depth_m: float | None
    month: int
    week_nr: int
    kwh_actual: float


def _iso_week(t: time.struct_time) -> int:
    """Return the ISO week number for a ``time.struct_time``.

    ``time.struct_time`` exposes ``tm_yday`` and ``tm_wday`` but not the ISO
    week number directly.  ``datetime.date.isocalendar`` is cleaner but
    importing ``datetime`` here keeps the module dependency-light; the
    calculation below is the standard ISO-8601 formula.
    """
    import datetime

    d = datetime.date(t.tm_year, t.tm_mon, t.tm_mday)
    return d.isocalendar()[1]


def build_training_rows(
    history_rows: list[WeatherHistoryRow],
    pv_rows: list[PvActualRow],
) -> list[TrainingRow]:
    """Join weather history with PV actuals and apply exclusion rules.

    Performs an inner join on ``hour_utc``.  Only hours present in both inputs
    pass through.  The result is filtered to remove night-time hours and hours
    with negative PV actuals.

    Hours absent from ``pv_rows`` because the ``ha_actuals`` layer excluded
    them (e.g. due to limiting sensor activity) simply do not appear in the
    join and therefore do not produce a training row.  The dataset builder does
    not need to know about limiting sensors; the exclusion is already applied
    upstream.

    Args:
        history_rows: Hourly weather history.  Must include at minimum
            ``hour_utc`` and ``ghi_wm2``.
        pv_rows: Per-hour PV production actuals in kWh.  Must have been
            pre-filtered to exclude hours with inverter throttling active.

    Returns:
        A list of ``TrainingRow`` instances in ascending ``hour_utc`` order,
        with night hours and negative actuals removed.
    """
    pv_by_hour: dict[int, float] = {r.hour_utc: r.kwh for r in pv_rows}

    result: list[TrainingRow] = []
    skipped_night = 0

    for weather in sorted(history_rows, key=lambda r: r.hour_utc):
        kwh = pv_by_hour.get(weather.hour_utc)
        if kwh is None:
            # No PV actual for this hour — inner join excludes it.
            continue

        if weather.ghi_wm2 <= _NIGHT_GHI_THRESHOLD_WM2:
            # Night-time hour: exclude to avoid teaching the model a trivial
            # zero pattern that would dominate predictions around sunrise/sunset.
            skipped_night += 1
            continue

        if kwh < 0.0:
            # Negative actuals result from cumulative rollover or meter resets
            # in HA long_term_statistics.  Including them would corrupt the
            # regression target.
            continue

        t = time.gmtime(weather.hour_utc)
        result.append(
            TrainingRow(
                hour_utc=weather.hour_utc,
                ghi_wm2=weather.ghi_wm2,
                wind_ms=weather.wind_ms,
                temp_c=weather.temp_c,
                rain_mm=weather.rain_mm,
                direct_wm2=weather.direct_wm2,
                diffuse_wm2=weather.diffuse_wm2,
                snowfall_cm=weather.snowfall_cm,
                snow_depth_m=weather.snow_depth_m,
                month=t.tm_mon,
                week_nr=_iso_week(t),
                kwh_actual=kwh,
            )
        )

    if skipped_night:
        logger.debug("Excluded %d night-time hours (GHI <= 5 W/m²).", skipped_night)

    # Log a warning if wind or temperature is consistently absent, so operators
    # know early that the weather model may not report these variables.
    if result:
        sample = result[:100]
        if all(r.wind_ms is None for r in sample):
            logger.warning(
                "wind_ms is None for the first %d training rows.  The weather "
                "model may not report wind speed; this column will be absent "
                "from the feature matrix.",
                len(sample),
            )
        if all(r.temp_c is None for r in sample):
            logger.warning(
                "temp_c is None for the first %d training rows.  The weather "
                "model may not report temperature; this column will be absent "
                "from the feature matrix.",
                len(sample),
            )

    return result
