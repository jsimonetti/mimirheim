"""Tests for pv_ml_learner.features."""

from __future__ import annotations

import calendar
import datetime
import math

import pytest

from pv_ml_learner.config import SiteConfig
from pv_ml_learner.dataset_builder import TrainingRow
from pv_ml_learner.storage import ForecastRow

_SITE = SiteConfig(latitude=52.21, longitude=5.97)

# pvlib NREL SPA for _SITE at 2026-06-21 11:30 UTC, the middle of the 11:00 hour.
_SPA_ELEVATION_11_30 = 61.19
_SPA_AZIMUTH_11_30 = 176.22

_OPTIONAL_WEATHER = ("wind_ms", "temp_c", "direct_wm2", "diffuse_wm2", "snowfall_cm", "snow_depth_m")


def _ts(year: int, month: int, day: int, hour: int) -> int:
    return int(calendar.timegm((year, month, day, hour, 0, 0, 0, 0, 0)))


def _row(hour_utc: int, **weather: float | None) -> TrainingRow:
    date = datetime.datetime.fromtimestamp(hour_utc, tz=datetime.timezone.utc)
    values: dict[str, float | None] = {
        "ghi_wm2": 200.0,
        "wind_ms": 3.0,
        "temp_c": 12.0,
        "rain_mm": 0.5,
        "direct_wm2": 120.0,
        "diffuse_wm2": 80.0,
        "snowfall_cm": 0.0,
        "snow_depth_m": 0.0,
    }
    values.update(weather)
    return TrainingRow(
        hour_utc=hour_utc,
        month=date.month,
        week_nr=date.isocalendar()[1],
        kwh_actual=1.5,
        **values,  # type: ignore[arg-type]
    )


def _forecast_row(step_ts: int, **weather: float | None) -> ForecastRow:
    values: dict[str, float | None] = {
        "ghi_wm2": 200.0,
        "temp_c": 12.0,
        "wind_ms": 3.0,
        "rain_mm": 0.5,
        "direct_wm2": 120.0,
        "diffuse_wm2": 80.0,
        "snowfall_cm": 0.0,
        "snow_depth_m": 0.0,
    }
    values.update(weather)
    return ForecastRow(step_ts=step_ts, **values)  # type: ignore[arg-type]


def _step(year: int, month: int, day: int, hour: int) -> datetime.datetime:
    return datetime.datetime(year, month, day, hour, tzinfo=datetime.timezone.utc)


class TestBuildTrainingMatrix:
    def test_expected_columns_with_all_features(self) -> None:
        from pv_ml_learner.features import build_training_matrix

        X, y = build_training_matrix([_row(_ts(2026, 6, 15, 10))], _SITE)

        assert set(X.columns) == {
            "ghi_wm2", "rain_mm", "sun_elevation_deg", "sun_azimuth_deg", "month", "week_nr",
            "wind_ms", "temp_c", "direct_wm2", "diffuse_wm2", "snowfall_cm", "snow_depth_m",
        }
        assert y.iloc[0] == pytest.approx(1.5)

    @pytest.mark.parametrize("column", _OPTIONAL_WEATHER)
    def test_optional_weather_column_absent_when_all_none(self, column: str) -> None:
        from pv_ml_learner.features import build_training_matrix

        X, _y = build_training_matrix([_row(_ts(2026, 6, 15, 10), **{column: None})], _SITE)

        assert column not in X.columns

    def test_optional_weather_column_kept_as_nan_when_partly_none(self) -> None:
        from pv_ml_learner.features import build_training_matrix

        rows = [_row(_ts(2026, 6, 15, 10)), _row(_ts(2026, 6, 15, 11), snow_depth_m=None)]
        X, _y = build_training_matrix(rows, _SITE)

        assert X["snow_depth_m"].iloc[0] == 0.0
        assert math.isnan(X["snow_depth_m"].iloc[1])

    def test_solar_position_is_taken_at_the_middle_of_the_hour(self) -> None:
        from pv_ml_learner.features import build_training_matrix

        X, _y = build_training_matrix([_row(_ts(2026, 6, 21, 11))], _SITE)

        assert X["sun_elevation_deg"].iloc[0] == pytest.approx(_SPA_ELEVATION_11_30, abs=0.05)
        assert X["sun_azimuth_deg"].iloc[0] == pytest.approx(_SPA_AZIMUTH_11_30, abs=0.05)

    def test_week_nr_year_boundary(self) -> None:
        from pv_ml_learner.features import build_training_matrix

        # 2024-12-30 is ISO week 1 of 2025.
        X, _y = build_training_matrix([_row(_ts(2024, 12, 30, 10))], _SITE)

        assert X["week_nr"].iloc[0] == 1

    def test_multiple_rows_shape(self) -> None:
        from pv_ml_learner.features import build_training_matrix

        rows = [_row(_ts(2026, 6, 15, h)) for h in range(6, 20)]
        X, y = build_training_matrix(rows, _SITE)

        assert X.shape[0] == 14
        assert y.shape[0] == 14


class TestBuildInferenceRow:
    def test_columns_match_training_with_all_features(self) -> None:
        from pv_ml_learner.features import build_inference_row, build_training_matrix

        X_train, _y = build_training_matrix([_row(_ts(2026, 6, 15, 10))], _SITE)
        feature_list = list(X_train.columns)
        step = _step(2026, 6, 16, 10)

        X_inf = build_inference_row(step, _forecast_row(int(step.timestamp())), feature_list, _SITE)

        assert list(X_inf.columns) == feature_list

    def test_columns_match_when_an_optional_column_was_absent_in_training(self) -> None:
        from pv_ml_learner.features import build_inference_row, build_training_matrix

        X_train, _y = build_training_matrix(
            [_row(_ts(2026, 6, 15, 10), direct_wm2=None)], _SITE
        )
        feature_list = list(X_train.columns)
        step = _step(2026, 6, 16, 10)

        X_inf = build_inference_row(step, _forecast_row(int(step.timestamp())), feature_list, _SITE)

        assert "direct_wm2" not in X_inf.columns
        assert list(X_inf.columns) == feature_list

    def test_missing_optional_forecast_value_becomes_nan(self) -> None:
        from pv_ml_learner.features import build_inference_row, build_training_matrix

        X_train, _y = build_training_matrix([_row(_ts(2026, 6, 15, 10))], _SITE)
        step = _step(2026, 6, 16, 10)

        X_inf = build_inference_row(
            step,
            _forecast_row(int(step.timestamp()), snow_depth_m=None),
            list(X_train.columns),
            _SITE,
        )

        assert math.isnan(X_inf["snow_depth_m"].iloc[0])

    def test_solar_position_is_taken_at_the_middle_of_the_hour(self) -> None:
        from pv_ml_learner.features import build_inference_row, build_training_matrix

        X_train, _y = build_training_matrix([_row(_ts(2026, 6, 15, 10))], _SITE)
        step = _step(2026, 6, 21, 11)

        X_inf = build_inference_row(
            step, _forecast_row(int(step.timestamp())), list(X_train.columns), _SITE
        )

        assert X_inf["sun_elevation_deg"].iloc[0] == pytest.approx(_SPA_ELEVATION_11_30, abs=0.05)
        assert X_inf["sun_azimuth_deg"].iloc[0] == pytest.approx(_SPA_AZIMUTH_11_30, abs=0.05)
        assert X_inf["month"].iloc[0] == 6
        assert X_inf["week_nr"].iloc[0] == 25

    def test_unknown_feature_raises(self) -> None:
        from pv_ml_learner.features import build_inference_row

        step = _step(2026, 6, 16, 10)

        with pytest.raises(ValueError, match="quarter"):
            build_inference_row(step, _forecast_row(int(step.timestamp())), ["quarter"], _SITE)
