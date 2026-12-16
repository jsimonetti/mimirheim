"""Tests for pv_ml_learner.solar_position.

Reference values come from pvlib's NREL SPA implementation
(``pvlib.solarposition.get_solarposition(method="nrel_numpy")``, true
elevation without refraction), computed once outside this project.
"""

from __future__ import annotations

import calendar

import pytest

from pv_ml_learner.solar_position import solar_position

# (UTC time, latitude, longitude, elevation_deg, azimuth_deg)
_SPA_REFERENCE = [
    ("2026-06-21 11:30", 52.21, 5.97, 61.19, 176.22),  # summer solstice, near noon
    ("2026-12-21 11:30", 52.21, 5.97, 14.35, 179.01),  # winter solstice, near noon
    ("2026-03-20 07:30", 52.21, 5.97, 15.82, 111.66),  # equinox morning
    ("2026-09-22 16:30", 52.21, 5.97, 9.04, 258.37),  # equinox evening
    ("2026-06-21 19:30", 52.21, 5.97, 2.89, 305.79),  # summer sunset, north-west
    ("2026-06-21 18:30", -33.87, 151.21, -30.27, 80.62),  # southern hemisphere, night
    ("2026-01-15 03:30", 35.68, 139.69, 32.42, 190.92),  # east of Greenwich, past noon
]


def _ts(label: str) -> int:
    date, clock = label.split()
    year, month, day = (int(p) for p in date.split("-"))
    hour, minute = (int(p) for p in clock.split(":"))
    return calendar.timegm((year, month, day, hour, minute, 0))


@pytest.mark.parametrize(("label", "lat", "lon", "elevation", "azimuth"), _SPA_REFERENCE)
def test_matches_spa_reference(
    label: str, lat: float, lon: float, elevation: float, azimuth: float
) -> None:
    position = solar_position(_ts(label), lat, lon)

    assert position.elevation_deg == pytest.approx(elevation, abs=0.05)
    assert position.azimuth_deg == pytest.approx(azimuth, abs=0.05)
