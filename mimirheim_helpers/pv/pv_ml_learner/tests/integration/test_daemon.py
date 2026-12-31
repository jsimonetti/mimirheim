"""Integration tests for pv_ml_learner.__main__.PvLearnerDaemon.

Each test instantiates the daemon with a real (in-memory) storage database
and a real (but tiny) model — all external I/O (Open-Meteo, HA) is
patched out. This validates the composition of the pipeline stages without
requiring a live broker or an active HA database.
"""

from __future__ import annotations

import calendar
import json
import logging
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from pv_ml_learner.config import (
    ArrayConfig,
    HaDiscoveryConfig,
    HomeAssistantConfig,
    HyperparamConfig,
    OpenMeteoConfig,
    PvLearnerConfig,
    SiteConfig,
    StorageConfig,
    TrainingConfig,
)
from pv_ml_learner.storage import ForecastRow, PvActualRow, WeatherHistoryRow


def _ts(year: int, month: int, day: int, hour: int) -> int:
    return int(calendar.timegm((year, month, day, hour, 0, 0, 0, 0, 0)))


# ---------------------------------------------------------------------------
# Row helpers
# ---------------------------------------------------------------------------


def _history_row(hour_utc: int, ghi: float = 200.0) -> WeatherHistoryRow:
    return WeatherHistoryRow(
        hour_utc=hour_utc, ghi_wm2=ghi,
        wind_ms=3.0, temp_c=12.0, rain_mm=0.5,
    )


def _forecast_row(step_ts: int, ghi: float = 200.0) -> ForecastRow:
    return ForecastRow(
        step_ts=step_ts, ghi_wm2=ghi, temp_c=12.0, wind_ms=3.0,
        rain_mm=0.5,
    )


def _pv_actual(
    hour_utc: int, kwh: float = 1.5, array_name: str = "main"
) -> PvActualRow:
    return PvActualRow(array_name=array_name, hour_utc=hour_utc, kwh=kwh)


# ---------------------------------------------------------------------------
# Synthetic data sets spanning enough calendar months to satisfy training
# ---------------------------------------------------------------------------


def _synthetic_history_rows(n_months: int = 3) -> list[WeatherHistoryRow]:
    rows = []
    for month in range(1, n_months + 1):
        for day in range(1, 4):
            for hour in range(8, 18):
                rows.append(_history_row(_ts(2024, month, day, hour)))
    return rows


def _synthetic_pv_rows(
    n_months: int = 3, array_name: str = "main"
) -> list[PvActualRow]:
    rows = []
    for month in range(1, n_months + 1):
        for day in range(1, 4):
            for hour in range(8, 18):
                rows.append(
                    _pv_actual(
                        _ts(2024, month, day, hour),
                        kwh=1.5 + hour * 0.05,
                        array_name=array_name,
                    )
                )
    return rows


def _synthetic_forecast_rows(n: int = 48) -> list[ForecastRow]:
    base = _ts(2024, 7, 1, 0)
    return [_forecast_row(base + i * 3600) for i in range(n)]


# ---------------------------------------------------------------------------
# Config and daemon fixture helpers
# ---------------------------------------------------------------------------


def _fast_grid() -> HyperparamConfig:
    return HyperparamConfig(
        n_estimators=[10], max_depth=[3], learning_rate=[0.1],
        subsample=[1.0], min_child_weight=[1],
    )


def _make_config(
    tmp_path: Path, *, array_names: list[str] | None = None
) -> PvLearnerConfig:
    """Return a valid PvLearnerConfig backed by tmp_path model files."""
    if array_names is None:
        array_names = ["main"]

    from helper_common.config import MqttConfig as _MqttConfig

    arrays = {
        name: ArrayConfig(
            peak_power_kwp=5.0,
            output_topic=f"mimir/input/pv_forecast/{name}",
            sum_entity_ids=[f"sensor.pv_{name}_energy"],
            model_path=str(tmp_path / f"model_{name}.joblib"),
            metadata_path=str(tmp_path / f"metadata_{name}.json"),
        )
        for name in array_names
    }

    return PvLearnerConfig(
        mqtt=_MqttConfig(host="localhost", port=1883, client_id="pv-learner"),
        signal_mimir=False,
        open_meteo=OpenMeteoConfig(forecast_horizon_hours=48),
        site=SiteConfig(latitude=52.1, longitude=5.2),
        homeassistant=HomeAssistantConfig(db_url="sqlite:////config/home-assistant_v2.db"),
        arrays=arrays,
        storage=StorageConfig(db_path=str(tmp_path / "pv_ml_learner.db")),
        training=TrainingConfig(
            train_trigger_topic="mimir/input/tools/pv_ml_learner/train",
            inference_trigger_topic="mimir/input/tools/pv_ml_learner/infer",
            min_months_required=3,
            n_cv_splits=2,
            hyperparams=_fast_grid(),
        ),
        ha_discovery=HaDiscoveryConfig(enabled=False),
    )


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


class TestTrainingCycle:
    def test_training_creates_model_file(self, tmp_path: Path) -> None:
        """run_training_cycle writes a model file when enough data is present."""
        from pv_ml_learner.__main__ import PvLearnerDaemon

        cfg = _make_config(tmp_path)
        daemon = PvLearnerDaemon(cfg, tmp_path / "config.yaml")
        client = MagicMock()

        history_rows = _synthetic_history_rows(n_months=3)
        pv_rows = _synthetic_pv_rows(n_months=3, array_name="main")
        forecast_rows = _synthetic_forecast_rows()

        with (
            patch("pv_ml_learner.__main__.fetch_weather_history_ranges", return_value=history_rows),
            patch(
                "pv_ml_learner.__main__._ingest_pv_actuals_from_ha",
                return_value=pv_rows,
            ),
            patch(
                "pv_ml_learner.__main__.fetch_forecast_snapshot",
                return_value=forecast_rows,
            ),
            patch("pv_ml_learner.__main__.publish_forecast"),
        ):
            daemon.run_training_cycle(client)

        assert Path(cfg.arrays["main"].model_path).exists()

    def test_insufficient_data_does_not_raise(self, tmp_path: Path) -> None:
        """run_training_cycle logs a warning but does not raise when data is sparse."""
        from pv_ml_learner.__main__ import PvLearnerDaemon

        cfg = _make_config(tmp_path)
        daemon = PvLearnerDaemon(cfg, tmp_path / "config.yaml")
        client = MagicMock()

        # Only 1 month of data — threshold is 3.
        history_rows = _synthetic_history_rows(n_months=1)
        pv_rows = _synthetic_pv_rows(n_months=1, array_name="main")
        forecast_rows = _synthetic_forecast_rows()

        with (
            patch("pv_ml_learner.__main__.fetch_weather_history_ranges", return_value=history_rows),
            patch(
                "pv_ml_learner.__main__._ingest_pv_actuals_from_ha",
                return_value=pv_rows,
            ),
            patch(
                "pv_ml_learner.__main__.fetch_forecast_snapshot",
                return_value=forecast_rows,
            ),
            patch("pv_ml_learner.__main__.publish_forecast"),
        ):
            daemon.run_training_cycle(client)

        # Model file must not exist — training was skipped due to insufficient data.
        assert not Path(cfg.arrays["main"].model_path).exists()

    def test_multi_array_training_creates_all_model_files(
        self, tmp_path: Path
    ) -> None:
        """Each array gets its own model file written by run_training_cycle."""
        from pv_ml_learner.__main__ import PvLearnerDaemon

        cfg = _make_config(tmp_path, array_names=["east", "west"])
        daemon = PvLearnerDaemon(cfg, tmp_path / "config.yaml")
        client = MagicMock()

        history_rows = _synthetic_history_rows(n_months=3)
        east_pv = _synthetic_pv_rows(n_months=3, array_name="east")
        west_pv = _synthetic_pv_rows(n_months=3, array_name="west")

        def _fake_ingest(array_name, array_cfg, ha_db_path, start_ts):
            return east_pv if array_name == "east" else west_pv

        forecast_rows = _synthetic_forecast_rows()

        with (
            patch("pv_ml_learner.__main__.fetch_weather_history_ranges", return_value=history_rows),
            patch(
                "pv_ml_learner.__main__._ingest_pv_actuals_from_ha",
                side_effect=_fake_ingest,
            ),
            patch(
                "pv_ml_learner.__main__.fetch_forecast_snapshot",
                return_value=forecast_rows,
            ),
            patch("pv_ml_learner.__main__.publish_forecast"),
        ):
            daemon.run_training_cycle(client)

        for array_name, array_cfg in cfg.arrays.items():
            assert Path(array_cfg.model_path).exists(), (
                f"Model file missing for array {array_name}"
            )


class TestInferenceCycle:
    def test_inference_publishes_per_array(self, tmp_path: Path) -> None:
        """run_inference_cycle calls publish_forecast exactly once per array."""
        from pv_ml_learner.__main__ import PvLearnerDaemon
        from pv_ml_learner.dataset_builder import build_training_rows
        from pv_ml_learner.trainer import train_model

        cfg = _make_config(tmp_path, array_names=["east", "west"])
        daemon = PvLearnerDaemon(cfg, tmp_path / "config.yaml")
        client = MagicMock()

        # Pre-train models for both arrays so inference can proceed.
        history_rows = _synthetic_history_rows(n_months=3)
        for array_name, array_cfg in cfg.arrays.items():
            pv_rows = _synthetic_pv_rows(n_months=3, array_name=array_name)
            training_rows = build_training_rows(history_rows, pv_rows)
            train_model(
                training_rows,
                cfg.training,
                array_cfg.model_path,
                array_cfg.metadata_path,
                weather_model="best_match",
                site=cfg.site,
            )

        forecast_rows = _synthetic_forecast_rows()
        published_topics: list[str] = []

        def _fake_publish(client, topic, steps, **kwargs):
            published_topics.append(topic)

        with (
            patch(
                "pv_ml_learner.__main__.fetch_forecast_snapshot",
                return_value=forecast_rows,
            ),
            patch("pv_ml_learner.__main__.publish_forecast", side_effect=_fake_publish),
        ):
            daemon.run_inference_cycle(client)

        expected = {a.output_topic for a in cfg.arrays.values()}
        assert set(published_topics) == expected

    def test_forecast_fetch_failure_skips_publishing(self, tmp_path: Path) -> None:
        """A forecast snapshot fetch failure causes the inference cycle to return early."""
        from pv_ml_learner.__main__ import PvLearnerDaemon
        from pv_ml_learner.open_meteo_fetcher import FetchError

        cfg = _make_config(tmp_path)
        daemon = PvLearnerDaemon(cfg, tmp_path / "config.yaml")
        client = MagicMock()

        with (
            patch(
                "pv_ml_learner.__main__.fetch_forecast_snapshot",
                side_effect=FetchError("network error"),
            ),
            patch("pv_ml_learner.__main__.publish_forecast") as mock_pub,
        ):
            daemon.run_inference_cycle(client)

        mock_pub.assert_not_called()

    def test_model_not_ready_skips_one_array(self, tmp_path: Path) -> None:
        """An array with no model is skipped; other arrays still publish."""
        from pv_ml_learner.__main__ import PvLearnerDaemon
        from pv_ml_learner.dataset_builder import build_training_rows
        from pv_ml_learner.trainer import train_model

        cfg = _make_config(tmp_path, array_names=["east", "west"])
        daemon = PvLearnerDaemon(cfg, tmp_path / "config.yaml")
        client = MagicMock()

        # Only train the "east" array; "west" has no model.
        history_rows = _synthetic_history_rows(n_months=3)
        east_cfg = cfg.arrays["east"]
        east_pv = _synthetic_pv_rows(n_months=3, array_name="east")
        training_rows = build_training_rows(history_rows, east_pv)
        train_model(
            training_rows,
            cfg.training,
            east_cfg.model_path,
            east_cfg.metadata_path,
            weather_model="best_match",
            site=cfg.site,
        )

        forecast_rows = _synthetic_forecast_rows()
        published_topics: list[str] = []

        def _fake_publish(client, topic, steps, **kwargs):
            published_topics.append(topic)

        with (
            patch(
                "pv_ml_learner.__main__.fetch_forecast_snapshot",
                return_value=forecast_rows,
            ),
            patch("pv_ml_learner.__main__.publish_forecast", side_effect=_fake_publish),
        ):
            daemon.run_inference_cycle(client)

        # Only "east" should have published; "west" has no model.
        assert published_topics == [east_cfg.output_topic]


# ---------------------------------------------------------------------------
# Ingest window
# ---------------------------------------------------------------------------

# A fixed "now" that is not on an hour boundary. The ingest window ends at the
# hour start 24 h earlier: 2026-05-31 12:00 UTC.
_NOW = _ts(2026, 6, 1, 12) + 1234
_WINDOW_END = _ts(2026, 5, 31, 12)


def _requested_ranges(
    tmp_path: Path,
    *,
    pv_rows: list[PvActualRow],
    stored_history: list[WeatherHistoryRow] | None = None,
) -> list[tuple[int, int]]:
    """Run one training cycle at _NOW and return the weather history ranges requested."""
    from pv_ml_learner.__main__ import PvLearnerDaemon
    from pv_ml_learner.storage import upsert_weather_history

    daemon = PvLearnerDaemon(_make_config(tmp_path), tmp_path / "config.yaml")
    if stored_history:
        with daemon._engine.begin() as conn:
            upsert_weather_history(conn, stored_history)

    fetch = MagicMock(return_value=[])
    clock = MagicMock()
    clock.time.return_value = _NOW
    with (
        patch("pv_ml_learner.__main__.time", new=clock),
        patch("pv_ml_learner.__main__.fetch_weather_history_ranges", new=fetch),
        patch("pv_ml_learner.__main__._ingest_pv_actuals_from_ha", return_value=pv_rows),
        patch("pv_ml_learner.__main__.fetch_forecast_snapshot", return_value=[]),
        patch("pv_ml_learner.__main__.publish_forecast"),
    ):
        daemon.run_training_cycle(MagicMock())

    fetch.assert_called_once()
    return list(fetch.call_args.kwargs["ranges"])


class TestIngestWindow:
    def test_incremental_fetch_overlaps_latest_stored_hour_by_48_hours(
        self, tmp_path: Path
    ) -> None:
        latest = _ts(2026, 5, 20, 5)
        ranges = _requested_ranges(
            tmp_path,
            pv_rows=[_pv_actual(_ts(2025, 1, 1, 0))],
            stored_history=[_history_row(_ts(2026, 5, 1, 0)), _history_row(latest)],
        )

        assert ranges == [(_ts(2026, 5, 18, 5), _WINDOW_END)]

    def test_first_run_starts_at_earliest_pv_actual(self, tmp_path: Path) -> None:
        earliest = _ts(2025, 9, 1, 0)
        ranges = _requested_ranges(
            tmp_path,
            pv_rows=[_pv_actual(earliest), _pv_actual(_ts(2026, 1, 1, 0))],
        )

        assert ranges == [(earliest, _WINDOW_END)]

    def test_first_run_looks_back_at_most_two_years_in_one_year_chunks(
        self, tmp_path: Path
    ) -> None:
        # PV actuals reach back three years; the window is capped at 730 days
        # before now, rounded down to the hour: 2024-06-01 12:00 UTC.
        ranges = _requested_ranges(
            tmp_path,
            pv_rows=[_pv_actual(_ts(2023, 6, 1, 0))],
        )

        assert ranges == [
            (_ts(2024, 6, 1, 12), _ts(2025, 6, 1, 11)),
            (_ts(2025, 6, 1, 12), _WINDOW_END),
        ]

    def test_first_run_without_pv_actuals_uses_the_two_year_cap(
        self, tmp_path: Path
    ) -> None:
        ranges = _requested_ranges(tmp_path, pv_rows=[])

        assert ranges[0][0] == _ts(2024, 6, 1, 12)
        assert ranges[-1][1] == _WINDOW_END


# ---------------------------------------------------------------------------
# Model metadata
# ---------------------------------------------------------------------------


class TestWeatherModelMetadata:
    def test_unset_weather_model_is_recorded_as_best_match(self, tmp_path: Path) -> None:
        from pv_ml_learner.__main__ import PvLearnerDaemon

        cfg = _make_config(tmp_path)
        daemon = PvLearnerDaemon(cfg, tmp_path / "config.yaml")

        with (
            patch(
                "pv_ml_learner.__main__.fetch_weather_history_ranges",
                return_value=_synthetic_history_rows(n_months=3),
            ),
            patch(
                "pv_ml_learner.__main__._ingest_pv_actuals_from_ha",
                return_value=_synthetic_pv_rows(n_months=3),
            ),
            patch("pv_ml_learner.__main__.fetch_forecast_snapshot", return_value=[]),
            patch("pv_ml_learner.__main__.publish_forecast"),
        ):
            daemon.run_training_cycle(MagicMock())

        meta = json.loads(Path(cfg.arrays["main"].metadata_path).read_text())
        assert meta["weather_model"] == "best_match"


# ---------------------------------------------------------------------------
# Configuration errors
# ---------------------------------------------------------------------------


def _assert_logged_without_traceback(caplog: pytest.LogCaptureFixture, text: str) -> None:
    errors = [r for r in caplog.records if r.levelno == logging.ERROR]
    assert any(text in r.getMessage() for r in errors)
    for record in caplog.records:
        assert "Traceback" not in record.getMessage()
        assert record.exc_info is None


class TestConfigurationError:
    def test_training_cycle_logs_and_trains_on_existing_data(
        self, tmp_path: Path, caplog: pytest.LogCaptureFixture
    ) -> None:
        from pv_ml_learner.__main__ import PvLearnerDaemon
        from pv_ml_learner.open_meteo_fetcher import ConfigurationError
        from pv_ml_learner.storage import upsert_weather_history

        cfg = _make_config(tmp_path)
        daemon = PvLearnerDaemon(cfg, tmp_path / "config.yaml")
        with daemon._engine.begin() as conn:
            upsert_weather_history(conn, _synthetic_history_rows(n_months=3))

        reason = "Open-Meteo rejected the request (HTTP 400: unknown model)"
        with (
            caplog.at_level(logging.INFO, logger="pv_ml_learner"),
            patch(
                "pv_ml_learner.__main__.fetch_weather_history_ranges",
                side_effect=ConfigurationError(reason),
            ),
            patch(
                "pv_ml_learner.__main__._ingest_pv_actuals_from_ha",
                return_value=_synthetic_pv_rows(n_months=3),
            ),
            patch("pv_ml_learner.__main__.fetch_forecast_snapshot", return_value=[]),
            patch("pv_ml_learner.__main__.publish_forecast"),
        ):
            daemon.run_training_cycle(MagicMock())

        assert Path(cfg.arrays["main"].model_path).exists()
        _assert_logged_without_traceback(caplog, reason)

    def test_inference_cycle_logs_and_skips_publishing(
        self, tmp_path: Path, caplog: pytest.LogCaptureFixture
    ) -> None:
        from pv_ml_learner.__main__ import PvLearnerDaemon
        from pv_ml_learner.open_meteo_fetcher import ConfigurationError

        daemon = PvLearnerDaemon(_make_config(tmp_path), tmp_path / "config.yaml")

        reason = "Open-Meteo rejected the API key (HTTP 401: invalid key)"
        with (
            caplog.at_level(logging.INFO, logger="pv_ml_learner"),
            patch(
                "pv_ml_learner.__main__.fetch_forecast_snapshot",
                side_effect=ConfigurationError(reason),
            ),
            patch("pv_ml_learner.__main__.publish_forecast") as mock_pub,
        ):
            result = daemon.run_inference_cycle(MagicMock())

        assert result.horizon_hours is None
        mock_pub.assert_not_called()
        _assert_logged_without_traceback(caplog, reason)
