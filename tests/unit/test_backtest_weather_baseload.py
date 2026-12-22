"""Unit tests for the pure helpers of scripts/backtest_weather_baseload.py.

The script is a local analysis tool, not a package module, so it is loaded
from its path. Database reads and the HTTP fetch are not exercised here.
"""

from __future__ import annotations

import importlib.util
import math
import sys
from datetime import UTC, date, datetime
from pathlib import Path
from types import ModuleType

import pytest

from baseload_weather.config import WeatherBaseloadConfig
from baseload_weather.recorder import RecorderHistory

H = 3600


def _load() -> ModuleType:
    path = Path(__file__).parents[2] / "scripts" / "backtest_weather_baseload.py"
    spec = importlib.util.spec_from_file_location("backtest_weather_baseload", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


bt = _load()


def test_acceptance_origins_for_a_pinned_end() -> None:
    """--end 2026-11-30, origin 23 UTC, 24 h, 28 days: origins score local 11-02 .. 11-29."""
    last_end = bt.cutoff(date(2026, 11, 30), "Europe/Amsterdam")
    assert last_end == datetime(2026, 11, 29, 23, tzinfo=UTC)
    origins = bt._origins(last_end, 28, 23, 24)
    assert origins[0] == datetime(2026, 11, 1, 23, tzinfo=UTC)
    assert origins[-1] == datetime(2026, 11, 28, 23, tzinfo=UTC)
    assert len(origins) == 28


def test_origin_endpoint_may_equal_the_last_end_but_not_pass_it() -> None:
    last_end = datetime(2026, 11, 29, 22, tzinfo=UTC)
    assert bt._origins(last_end, 1, 22, 24) == [datetime(2026, 11, 28, 22, tzinfo=UTC)]
    assert bt._origins(last_end, 1, 23, 24) == [datetime(2026, 11, 27, 23, tzinfo=UTC)]


def _payload(times: list[str], latest: list[float | None], day1: list[float | None]) -> dict:
    return {"hourly": {"time": times, "temperature_2m": latest, "temperature_2m_previous_day1": day1}}


def test_parse_archive_keeps_finite_values_only() -> None:
    payload = _payload(["2026-11-24T00:00", "2026-11-24T01:00", "2026-11-24T02:00"],
                       [1.0, None, 3.0], [0.5, 1.5, math.nan])
    t0 = int(datetime(2026, 11, 24, tzinfo=UTC).timestamp())
    assert bt.parse_archive(payload, "temperature_2m") == {t0: 1.0, t0 + 2 * H: 3.0}
    assert bt.parse_archive(payload, "temperature_2m_previous_day1") == {t0: 0.5, t0 + H: 1.5}


def test_parse_archive_rejects_a_response_without_the_series() -> None:
    with pytest.raises(ValueError):
        bt.parse_archive({"hourly": {"time": []}}, "temperature_2m")


class TestForecastInput:
    origin = 100 * H
    end = origin + 3 * H

    def test_replaces_every_hour_from_the_origin_and_keeps_24_hours_before(self) -> None:
        recorded = {ts: 1.0 for ts in range(self.origin - 30 * H, self.end + H, H)}
        archive = {ts: 9.0 for ts in range(self.origin - 5 * H, self.end + 5 * H, H)}
        temps = bt.forecast_input(recorded, archive, self.origin, self.end)
        assert temps is not None
        assert sorted(temps) == list(range(self.origin - 24 * H, self.end + H, H))
        assert all(v == 1.0 for ts, v in temps.items() if ts < self.origin)
        assert all(v == 9.0 for ts, v in temps.items() if ts >= self.origin)

    @pytest.mark.parametrize("missing", [origin + H, origin, end])
    def test_a_missing_archive_hour_skips_the_origin(self, missing: int) -> None:
        archive = {ts: 9.0 for ts in range(self.origin, self.end + H, H) if ts != missing}
        assert bt.forecast_input({}, archive, self.origin, self.end) is None


@pytest.mark.parametrize(
    ("temp", "name"),
    [(-0.1, "below 0 C"), (0.0, "0 to 4 C"), (4.0, "0 to 4 C"), (4.01, "above 4 C"), (None, None)],
)
def test_band_boundaries(temp: float | None, name: str | None) -> None:
    assert bt.band(temp) == name


def _result(actual: float, weather: float, mean_temp: float | None) -> object:
    return bt.OriginResult(
        origin=datetime(2026, 11, 24, 23, tzinfo=UTC), hours=24, actual_kwh=actual, weather_kwh=weather,
        same_hour_kwh=actual, weather_hourly_mae=0.1, same_hour_hourly_mae=0.2, temp_change_c=None,
        mean_temp_c=mean_temp, t_base_c=14.0, curvature_per_k=0.04,
    )


def test_summary_reports_bias_sign_and_bands() -> None:
    results = [_result(20.0, 25.0, 5.0), _result(30.0, 26.0, -1.0), _result(10.0, 10.0, None)]
    report = bt.summarise(results, 3.0)
    assert "Mean above 4 C (1 origins)" in report and "bias weather +5.00" in report
    assert "Mean below 0 C (1 origins)" in report and "bias weather -4.00" in report
    assert "Mean 0 to 4 C: no origins" in report
    assert "without a recorded temperature in their scored hours: 1" in report


def test_archived_day1_rejects_horizons_above_24_hours() -> None:
    with pytest.raises(SystemExit):
        bt.main(["--config", "unused.yaml", "--forecast-temps", "archived-day1", "--horizon", "25"])


# ---------------------------------------------------------------------------
# run_origins and scoring_history with a stand-in recorder
# ---------------------------------------------------------------------------

ORIGINS = [datetime(2026, 11, d, 23, tzinfo=UTC) for d in (20, 21, 22)]
NO_ACTUALS = ORIGINS[1]


def _config() -> WeatherBaseloadConfig:
    return WeatherBaseloadConfig.model_validate({
        "mqtt": {"host": "localhost"},
        "homeassistant": {
            "db_url": "sqlite:////unused.db",
            "sum_entities": [{"entity_id": "sensor.load"}],
            "temperature_entity": {"entity_id": "sensor.outdoor"},
        },
        "weather_forecast": {"latitude": 0.0, "longitude": 0.0},
        "model": {"timezone": "Europe/Amsterdam", "lookback_days": 7, "smoothing_hours": 6.0},
    })


def _temp(ts: int) -> float:
    return 8.0 + 6.0 * math.sin(ts / 86400 * 1.3) + 2.0 * math.sin(ts / 86400 * 2 * math.pi)


def _has_actual(ts: int) -> bool:
    start = int(NO_ACTUALS.timestamp())
    return not start <= ts < start + 24 * H


class _Recorder:
    """Stand-in for fetch_history: load = 1 + 0.3 * max(0, 15 - T), recorded as is."""

    def __init__(self) -> None:
        self.calls: list[tuple[int, int]] = []

    def __call__(self, config: object, *, start_ts: int, end_ts: int) -> RecorderHistory:
        self.calls.append((start_ts, end_ts))
        hours = range(start_ts, end_ts, H)
        energy = {ts: 1.0 + 0.3 * max(0.0, 15.0 - _temp(ts)) for ts in hours if _has_actual(ts)}
        return RecorderHistory(energy={"sensor.load": energy}, temperature_c={ts: _temp(ts) for ts in hours})


def test_scoring_history_keeps_energy_before_the_last_endpoint() -> None:
    recorder = _Recorder()
    scoring = bt.scoring_history(_config(), ORIGINS, 24, recorder)
    endpoint = int(ORIGINS[-1].timestamp()) + 24 * H
    assert recorder.calls == [(int(ORIGINS[0].timestamp()) - 24 * H, endpoint), (endpoint, endpoint + H)]
    assert max(scoring.energy["sensor.load"]) < endpoint
    assert max(scoring.temperature_c) == endpoint


def test_run_origins_counts_skips_and_uses_archived_temperatures() -> None:
    config = _config()
    first, last = int(ORIGINS[0].timestamp()), int(ORIGINS[-1].timestamp())
    # 10 K colder than recorded everywhere, with one hour missing in the first horizon.
    archive = {ts: _temp(ts) - 10.0 for ts in range(first - 24 * H, last + 25 * H, H)}
    del archive[first + 5 * H]
    recorded, _, _ = bt.run_origins(config, ORIGINS, 24, 7, 1.0, None, _Recorder())
    results, incomplete, failed = bt.run_origins(config, ORIGINS, 24, 7, 1.0, archive, _Recorder())
    assert (incomplete, failed) == (1, 1)
    assert [r.origin for r in results] == [ORIGINS[2]]
    by_origin = {r.origin: r for r in recorded}
    assert by_origin.keys() == {ORIGINS[0], ORIGINS[2]}
    archived, measured = results[0], by_origin[ORIGINS[2]]
    assert archived.weather_kwh > measured.weather_kwh + 24 * 0.3 * 5.0  # the colder forecast was used
    assert archived.actual_kwh == measured.actual_kwh
    assert archived.mean_temp_c == pytest.approx(measured.mean_temp_c)  # bands use recorded temperatures
    start = int(ORIGINS[2].timestamp())
    assert measured.mean_temp_c == pytest.approx(sum(_temp(ts) for ts in range(start, start + 24 * H, H)) / 24)
