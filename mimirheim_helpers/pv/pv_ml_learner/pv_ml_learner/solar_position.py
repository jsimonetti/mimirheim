"""Solar position (elevation and azimuth) for a site and a moment in time.

This module provides ``solar_position``, used by ``features`` to describe the
sun's geometry for each hour. It implements the NOAA solar position
algorithm (after Meeus, "Astronomical Algorithms"), accurate to about 0.01
degree for current dates, which is far below what an hourly model can use.

What this module does not do:
- It does not apply atmospheric refraction. The elevation is the true
  geometric elevation.
- It does not compute irradiance, sunrise or sunset times.
- It does not import any other pv_ml_learner module or perform I/O.
"""

from __future__ import annotations

import math
from typing import NamedTuple

_UNIX_EPOCH_JULIAN_DAY = 2440587.5
_J2000_JULIAN_DAY = 2451545.0
_DAYS_PER_JULIAN_CENTURY = 36525.0
_SECONDS_PER_DAY = 86400.0


class SolarPosition(NamedTuple):
    """The sun's position as seen from a site.

    Attributes:
        elevation_deg: Degrees above the horizon; negative when the sun is
            below it.
        azimuth_deg: Degrees clockwise from true north, in [0, 360).
    """

    elevation_deg: float
    azimuth_deg: float


def solar_position(ts: float, latitude: float, longitude: float) -> SolarPosition:
    """Return the sun's elevation and azimuth at a UTC instant.

    Args:
        ts: UTC Unix timestamp in seconds.
        latitude: Site latitude in decimal degrees, north positive.
        longitude: Site longitude in decimal degrees, east positive.

    Returns:
        The true (unrefracted) solar elevation and the azimuth.
    """
    julian_day = ts / _SECONDS_PER_DAY + _UNIX_EPOCH_JULIAN_DAY
    t = (julian_day - _J2000_JULIAN_DAY) / _DAYS_PER_JULIAN_CENTURY

    mean_longitude = (280.46646 + t * (36000.76983 + t * 0.0003032)) % 360.0
    mean_anomaly = 357.52911 + t * (35999.05029 - 0.0001537 * t)
    eccentricity = 0.016708634 - t * (0.000042037 + 0.0000001267 * t)
    m = math.radians(mean_anomaly)
    equation_of_centre = (
        math.sin(m) * (1.914602 - t * (0.004817 + 0.000014 * t))
        + math.sin(2 * m) * (0.019993 - 0.000101 * t)
        + math.sin(3 * m) * 0.000289
    )
    omega = math.radians(125.04 - 1934.136 * t)
    apparent_longitude = math.radians(
        mean_longitude + equation_of_centre - 0.00569 - 0.00478 * math.sin(omega)
    )
    mean_obliquity = 23.0 + (26.0 + (21.448 - t * (46.815 + t * (0.00059 - t * 0.001813))) / 60.0) / 60.0
    obliquity = math.radians(mean_obliquity + 0.00256 * math.cos(omega))
    declination = math.asin(math.sin(obliquity) * math.sin(apparent_longitude))

    # Equation of time: how far apparent solar time runs ahead of mean solar
    # time, in minutes.
    y = math.tan(obliquity / 2) ** 2
    l0 = math.radians(mean_longitude)
    equation_of_time_min = 4.0 * math.degrees(
        y * math.sin(2 * l0)
        - 2 * eccentricity * math.sin(m)
        + 4 * eccentricity * y * math.sin(m) * math.cos(2 * l0)
        - 0.5 * y * y * math.sin(4 * l0)
        - 1.25 * eccentricity * eccentricity * math.sin(2 * m)
    )

    utc_minutes = (ts % _SECONDS_PER_DAY) / 60.0
    true_solar_minutes = (utc_minutes + equation_of_time_min + 4.0 * longitude) % 1440.0
    # Hour angle: 0 at solar noon, negative in the morning.
    hour_angle = math.radians(true_solar_minutes / 4.0 - 180.0)

    lat = math.radians(latitude)
    sin_elevation = math.sin(lat) * math.sin(declination) + math.cos(lat) * math.cos(
        declination
    ) * math.cos(hour_angle)
    elevation = math.degrees(math.asin(max(-1.0, min(1.0, sin_elevation))))
    azimuth = (
        math.degrees(
            math.atan2(
                math.sin(hour_angle),
                math.cos(hour_angle) * math.sin(lat) - math.tan(declination) * math.cos(lat),
            )
        )
        + 180.0
    ) % 360.0
    return SolarPosition(elevation_deg=elevation, azimuth_deg=azimuth)
