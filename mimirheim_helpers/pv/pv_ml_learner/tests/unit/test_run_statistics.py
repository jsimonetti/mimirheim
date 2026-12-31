"""Tests for the run statistics of the two cycles of PvLearnerDaemon.

Training and prediction report on topics of their own, so that the sensors of
one never show a run of the other. The tests replace the cycles themselves and
the clock, and look at the messages that the daemon publishes.
"""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from helper_common.cycle import CycleResult

from pv_ml_learner.__main__ import PvLearnerDaemon
from pv_ml_learner.config import PvLearnerConfig
from pv_ml_learner.open_meteo_fetcher import ConfigurationError, FetchError
from pv_ml_learner.predictor import ModelNotReadyError
from pv_ml_learner.trainer import InsufficientDataError

_STATS = "stats/pv"
_TRAIN_TRIGGER = "mimir/input/tools/pv_ml_learner/train"
_INFER_TRIGGER = "mimir/input/tools/pv_ml_learner/infer"


def _make_daemon(
    tmp_path: Path, stats_topic: str | None = _STATS, arrays: tuple[str, ...] = ("main",)
) -> PvLearnerDaemon:
    for name in arrays:
        # Without a model the daemon starts training on connect.
        _model_path(tmp_path, name).touch()
    config = PvLearnerConfig.model_validate(
        {
            "mqtt": {"host": "localhost"},
            "site": {"latitude": 52.1, "longitude": 5.2},
            "homeassistant": {"db_url": "sqlite:////config/home-assistant_v2.db"},
            "arrays": {
                name: {
                    "peak_power_kwp": 5.0,
                    "sum_entity_ids": [f"sensor.pv_{name}_energy"],
                    "output_topic": f"pv/{name}",
                    "model_path": str(_model_path(tmp_path, name)),
                    "metadata_path": str(tmp_path / f"metadata_{name}.json"),
                }
                for name in arrays
            },
            "storage": {"db_path": str(tmp_path / "pv.db")},
            "training": {},
            "ha_discovery": {"enabled": True, "forecast_sensor": False},
            "stats_topic": stats_topic,
        }
    )
    with patch("helper_common.daemon.mqtt.Client"):
        return PvLearnerDaemon(config, tmp_path / "config.yaml")


def _model_path(tmp_path: Path, array_name: str) -> Path:
    return tmp_path / f"model_{array_name}.joblib"


def _trigger(daemon: PvLearnerDaemon, topic: str) -> None:
    message = SimpleNamespace(topic=topic, payload=b"", retain=False)
    daemon._on_message(daemon._client, None, message)


def _connect(daemon: PvLearnerDaemon) -> None:
    daemon._on_connect(daemon._client, None, None, MagicMock(is_failure=False), None)


def _published(daemon: PvLearnerDaemon) -> list[tuple[str, Any, bool]]:
    """Return topic, payload and retain flag of every published message."""
    calls = daemon._client.publish.call_args_list
    return [
        (
            call.args[0],
            call.args[1] if len(call.args) > 1 else call.kwargs["payload"],
            call.kwargs["retain"],
        )
        for call in calls
    ]


def _stats(daemon: PvLearnerDaemon) -> dict[str, dict[str, Any]]:
    """Return the statistics the daemon published, by topic."""
    return {
        topic: json.loads(payload)
        for topic, payload, retain in _published(daemon)
        if topic.startswith(_STATS) and payload is not None and retain
    }


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    clock = SimpleNamespace(seconds=100.0)
    monkeypatch.setattr(
        "pv_ml_learner.__main__.time",
        SimpleNamespace(monotonic=lambda: clock.seconds, time=lambda: 1_800_000_000.0),
    )
    return clock


def test_each_cycle_reports_on_its_own_topic(tmp_path: Path, clock: SimpleNamespace) -> None:
    daemon = _make_daemon(tmp_path)

    def train(client: object) -> CycleResult:
        clock.seconds += 90.0
        return CycleResult(horizon_hours=48.0)

    with (
        patch.object(daemon, "run_training_cycle", train),
        patch.object(daemon, "run_inference_cycle", return_value=CycleResult(horizon_hours=24.0)),
    ):
        _trigger(daemon, _TRAIN_TRIGGER)
        _trigger(daemon, _INFER_TRIGGER)

    stats = _stats(daemon)
    assert set(stats) == {"stats/pv/train", "stats/pv/infer"}
    assert stats["stats/pv/train"]["duration_s"] == pytest.approx(90.0)
    assert stats["stats/pv/train"]["horizon_hours"] == 48
    assert stats["stats/pv/infer"]["duration_s"] == pytest.approx(0.0)
    assert stats["stats/pv/infer"]["horizon_hours"] == 24


def test_a_failed_cycle_is_reported_on_its_own_topic(
    tmp_path: Path, clock: SimpleNamespace
) -> None:
    daemon = _make_daemon(tmp_path)

    with patch.object(daemon, "run_training_cycle", side_effect=RuntimeError("no data")):
        _trigger(daemon, _TRAIN_TRIGGER)

    assert [(topic, s["success"]) for topic, s in _stats(daemon).items()] == [
        ("stats/pv/train", False)
    ]


def _stats_messages(daemon: PvLearnerDaemon) -> list[tuple[str, dict[str, Any]]]:
    """Return every statistics message in order, so that a double report shows."""
    return [
        (topic, json.loads(payload))
        for topic, payload, _ in _published(daemon)
        if topic.startswith(_STATS) and payload is not None
    ]


def test_a_training_run_that_starts_without_a_model_is_reported_once(
    tmp_path: Path, clock: SimpleNamespace
) -> None:
    daemon = _make_daemon(tmp_path)
    _model_path(tmp_path, "main").unlink()

    def predict(client: object) -> CycleResult:
        clock.seconds += 90.0
        return CycleResult(horizon_hours=48.0)

    # The training itself is real up to its data sources, so that the prediction
    # it ends with takes part.
    with (
        patch("pv_ml_learner.__main__._ingest_pv_actuals_from_ha", return_value=[]),
        patch("pv_ml_learner.__main__.fetch_weather_history_ranges", return_value=[]),
        patch("pv_ml_learner.__main__.train_model"),
        patch.object(daemon, "run_inference_cycle", predict),
    ):
        _connect(daemon)

    [(topic, stats)] = _stats_messages(daemon)
    assert topic == "stats/pv/train"
    assert stats["success"] is True
    assert stats["duration_s"] == pytest.approx(90.0)
    assert stats["horizon_hours"] == 48


def test_a_failed_training_run_without_a_model_is_reported_once(
    tmp_path: Path, clock: SimpleNamespace, caplog: pytest.LogCaptureFixture
) -> None:
    daemon = _make_daemon(tmp_path)
    _model_path(tmp_path, "main").unlink()

    with patch.object(daemon, "run_training_cycle", side_effect=RuntimeError("no data")):
        _connect(daemon)

    [(topic, stats)] = _stats_messages(daemon)
    assert topic == "stats/pv/train"
    assert stats["success"] is False
    assert stats["horizon_hours"] is None
    assert "RuntimeError: no data" in caplog.text


def _train_with(
    daemon: PvLearnerDaemon,
    tmp_path: Path,
    errors: dict[str, Exception],
    ingest: Any = lambda *_: [],
    history: Exception | None = None,
) -> list[str]:
    """Trigger a training run in which the training of the arrays in ``errors`` fails.

    The data sources, the training of one model and the prediction with one model
    are replaced. An array has a model if its model file exists. ``ingest`` reads
    the production of an array from Home Assistant, and ``history`` is the error
    that fetching the weather history raises.

    Returns:
        The topics on which the run published a forecast.
    """

    def train(rows: object, config: object, model_path: str, *_: Any, **__: Any) -> None:
        for name, error in errors.items():
            if model_path == str(_model_path(tmp_path, name)):
                raise error
        Path(model_path).touch()

    def predict(rows: object, model_path: str, *_: Any, **__: Any) -> list[None]:
        if not Path(model_path).exists():
            raise ModelNotReadyError("no model file")
        return [None] * 48

    with (
        patch("pv_ml_learner.__main__._ingest_pv_actuals_from_ha", ingest),
        patch(
            "pv_ml_learner.__main__.fetch_weather_history_ranges",
            side_effect=history,
            return_value=[],
        ),
        patch("pv_ml_learner.__main__.fetch_forecast_snapshot", return_value=[]),
        patch("pv_ml_learner.__main__.train_model", train),
        patch("pv_ml_learner.__main__.predict_forecast", predict),
        patch("pv_ml_learner.__main__.publish_forecast") as publish,
    ):
        _trigger(daemon, _TRAIN_TRIGGER)
    return [call.args[1] for call in publish.call_args_list]


def test_a_training_run_with_a_model_for_every_array_is_a_success(
    tmp_path: Path, clock: SimpleNamespace
) -> None:
    daemon = _make_daemon(tmp_path, arrays=("east", "west"))

    assert _train_with(daemon, tmp_path, errors={}) == ["pv/east", "pv/west"]

    [(topic, stats)] = _stats_messages(daemon)
    assert (topic, stats["success"], stats["horizon_hours"]) == ("stats/pv/train", True, 48)


@pytest.mark.parametrize(
    ("error", "has_traceback"),
    [
        pytest.param(InsufficientDataError("only 1 month"), False, id="skipped"),
        pytest.param(RuntimeError("disk full"), True, id="failed"),
    ],
)
def test_a_training_run_without_a_result_for_one_array_is_not_a_success(
    tmp_path: Path,
    clock: SimpleNamespace,
    caplog: pytest.LogCaptureFixture,
    error: Exception,
    has_traceback: bool,
) -> None:
    daemon = _make_daemon(tmp_path, arrays=("east", "west"))
    _model_path(tmp_path, "east").unlink()
    _model_path(tmp_path, "west").unlink()

    # The first array fails, so this also shows that the second is still trained.
    published = _train_with(daemon, tmp_path, errors={"east": error})

    assert published == ["pv/west"]
    [(topic, stats)] = _stats_messages(daemon)
    assert topic == "stats/pv/train"
    assert stats["success"] is False
    # The hours that the prediction at the end did publish.
    assert stats["horizon_hours"] == 48
    [message] = [m for m in caplog.messages if "Array east" in m and "training" in m and str(error) in m]
    assert ("Traceback" in message) is has_traceback


def test_an_array_that_could_not_be_trained_keeps_its_earlier_model(
    tmp_path: Path, clock: SimpleNamespace
) -> None:
    daemon = _make_daemon(tmp_path, arrays=("east", "west"))

    published = _train_with(daemon, tmp_path, errors={"east": RuntimeError("disk full")})

    assert published == ["pv/east", "pv/west"]
    [(_, stats)] = _stats_messages(daemon)
    assert (stats["success"], stats["horizon_hours"]) == (False, 48)


def test_a_training_run_without_any_model_has_no_horizon(
    tmp_path: Path, clock: SimpleNamespace
) -> None:
    daemon = _make_daemon(tmp_path)
    _model_path(tmp_path, "main").unlink()

    published = _train_with(daemon, tmp_path, errors={"main": InsufficientDataError("no data")})

    assert published == []
    [(_, stats)] = _stats_messages(daemon)
    assert (stats["success"], stats["horizon_hours"]) == (False, None)
    # No payload field was added or removed.
    assert set(stats) == {"ts", "success", "duration_s", "horizon_hours", "exit_code", "exit_message"}


def test_an_unread_source_of_one_array_makes_the_training_run_fail(
    tmp_path: Path, clock: SimpleNamespace, caplog: pytest.LogCaptureFixture
) -> None:
    """Every array gets a model from the stored data, and still the run did not do its work."""
    daemon = _make_daemon(tmp_path, arrays=("east", "west"))
    ingested: list[str] = []

    def ingest(array_name: str, *_: Any) -> list[None]:
        ingested.append(array_name)
        if array_name == "east":
            raise RuntimeError("database is locked")
        return []

    published = _train_with(daemon, tmp_path, errors={}, ingest=ingest)

    assert ingested == ["east", "west"]
    assert published == ["pv/east", "pv/west"]
    [(topic, stats)] = _stats_messages(daemon)
    assert (topic, stats["success"], stats["horizon_hours"]) == ("stats/pv/train", False, 48)
    assert any("Array east" in m and "database is locked" in m for m in caplog.messages)


@pytest.mark.parametrize("error", [FetchError("timed out"), ConfigurationError("unknown model")])
def test_a_training_run_without_new_weather_history_is_not_a_success(
    tmp_path: Path, clock: SimpleNamespace, caplog: pytest.LogCaptureFixture, error: Exception
) -> None:
    daemon = _make_daemon(tmp_path, arrays=("east", "west"))

    published = _train_with(daemon, tmp_path, errors={}, history=error)

    assert published == ["pv/east", "pv/west"]
    [(topic, stats)] = _stats_messages(daemon)
    assert (topic, stats["success"], stats["horizon_hours"]) == ("stats/pv/train", False, 48)
    assert any("Weather history" in m and str(error) in m for m in caplog.messages)


def _predict_with(
    daemon: PvLearnerDaemon,
    results: dict[str, int | Exception],
    snapshot: Exception | None = None,
    publish_error: dict[str, Exception] | None = None,
    trigger: str = _INFER_TRIGGER,
) -> list[str]:
    """Trigger a run and return the topics on which it published a forecast.

    Args:
        daemon: The daemon under test.
        results: The number of steps that the model of each array predicts, or
            the error that the prediction raises.
        snapshot: The error that fetching the weather forecast raises.
        publish_error: The error that publishing raises, by topic.
        trigger: The trigger topic. A training run here succeeds up to the
            prediction at its end.
    """
    published: list[str] = []

    def predict(rows: object, model_path: str, *_: Any, **__: Any) -> list[None]:
        result = results[Path(model_path).stem.removeprefix("model_")]
        if isinstance(result, Exception):
            raise result
        return [None] * result

    def publish(client: object, topic: str, *_: Any, **__: Any) -> None:
        if publish_error and topic in publish_error:
            raise publish_error[topic]
        published.append(topic)

    with (
        patch("pv_ml_learner.__main__._ingest_pv_actuals_from_ha", return_value=[]),
        patch("pv_ml_learner.__main__.fetch_weather_history_ranges", return_value=[]),
        patch("pv_ml_learner.__main__.train_model"),
        patch(
            "pv_ml_learner.__main__.fetch_forecast_snapshot",
            side_effect=snapshot,
            return_value=[],
        ),
        patch("pv_ml_learner.__main__.predict_forecast", predict),
        patch("pv_ml_learner.__main__.publish_forecast", publish),
    ):
        _trigger(daemon, trigger)
    return published


def test_a_prediction_for_every_array_is_a_success(tmp_path: Path, clock: SimpleNamespace) -> None:
    daemon = _make_daemon(tmp_path, arrays=("east", "west"))

    assert _predict_with(daemon, {"east": 24, "west": 48}) == ["pv/east", "pv/west"]

    [(topic, stats)] = _stats_messages(daemon)
    assert (topic, stats["success"], stats["horizon_hours"]) == ("stats/pv/infer", True, 48)


@pytest.mark.parametrize(
    ("results", "publish_error", "reason", "topics"),
    [
        pytest.param(
            {"east": RuntimeError("bad model file"), "west": 48},
            None,
            "bad model file",
            ["pv/west"],
            id="prediction",
        ),
        pytest.param(
            {"east": 48, "west": 48},
            {"pv/east": RuntimeError("message dropped")},
            "message dropped",
            ["pv/west"],
            id="publishing",
        ),
        # Open-Meteo answered, but without a usable hour.
        pytest.param(
            {"east": 0, "west": 48}, None, "no hours", ["pv/east", "pv/west"], id="empty forecast"
        ),
    ],
)
def test_a_prediction_that_fails_for_one_array_is_not_a_success(
    tmp_path: Path,
    clock: SimpleNamespace,
    caplog: pytest.LogCaptureFixture,
    results: dict[str, int | Exception],
    publish_error: dict[str, Exception] | None,
    reason: str,
    topics: list[str],
) -> None:
    daemon = _make_daemon(tmp_path, arrays=("east", "west"))

    # The first array fails, so this also shows that the second still gets its forecast.
    assert _predict_with(daemon, results, publish_error=publish_error) == topics

    [(topic, stats)] = _stats_messages(daemon)
    assert (topic, stats["success"], stats["horizon_hours"]) == ("stats/pv/infer", False, 48)
    assert any("Array east" in m and reason in m for m in caplog.messages)


@pytest.mark.parametrize("error", [FetchError("timed out"), ConfigurationError("unknown model")])
def test_a_prediction_without_a_weather_forecast_is_not_a_success(
    tmp_path: Path, clock: SimpleNamespace, caplog: pytest.LogCaptureFixture, error: Exception
) -> None:
    daemon = _make_daemon(tmp_path)

    assert _predict_with(daemon, {"main": 48}, snapshot=error) == []

    [(topic, stats)] = _stats_messages(daemon)
    assert (topic, stats["success"], stats["horizon_hours"]) == ("stats/pv/infer", False, None)
    assert any("Forecast snapshot" in m and str(error) in m for m in caplog.messages)
    # No payload field was added or removed.
    assert set(stats) == {"ts", "success", "duration_s", "horizon_hours", "exit_code", "exit_message"}


@pytest.mark.parametrize(
    ("west", "horizon"),
    [pytest.param(48, 48, id="one array"), pytest.param(ModelNotReadyError("none"), None, id="all")],
)
def test_an_array_without_a_model_does_not_make_a_prediction_fail(
    tmp_path: Path, clock: SimpleNamespace, west: int | Exception, horizon: int | None
) -> None:
    """The training reports a missing model. Without any model the horizon is empty."""
    daemon = _make_daemon(tmp_path, arrays=("east", "west"))

    _predict_with(daemon, {"east": ModelNotReadyError("no model file"), "west": west})

    [(topic, stats)] = _stats_messages(daemon)
    assert (topic, stats["success"], stats["horizon_hours"]) == ("stats/pv/infer", True, horizon)


def test_a_training_run_whose_prediction_fails_is_not_a_success(
    tmp_path: Path, clock: SimpleNamespace
) -> None:
    """That prediction has no report of its own."""
    daemon = _make_daemon(tmp_path)

    _predict_with(daemon, {"main": RuntimeError("bad model file")}, trigger=_TRAIN_TRIGGER)

    [(topic, stats)] = _stats_messages(daemon)
    assert (topic, stats["success"], stats["horizon_hours"]) == ("stats/pv/train", False, None)


def test_connecting_with_a_model_reports_no_run(tmp_path: Path) -> None:
    daemon = _make_daemon(tmp_path)

    with patch.object(daemon, "run_training_cycle") as train:
        _connect(daemon)

    train.assert_not_called()
    assert _stats_messages(daemon) == []


def test_no_statistics_without_a_stats_topic(tmp_path: Path, clock: SimpleNamespace) -> None:
    daemon = _make_daemon(tmp_path, stats_topic=None)

    with patch.object(daemon, "run_inference_cycle", return_value=CycleResult(horizon_hours=24.0)):
        _connect(daemon)
        daemon._client.reset_mock()
        _trigger(daemon, _INFER_TRIGGER)

    daemon._client.publish.assert_not_called()


def test_the_sensors_read_their_own_topic_and_keep_their_unique_ids(tmp_path: Path) -> None:
    daemon = _make_daemon(tmp_path)

    _connect(daemon)

    sensors = {
        body["unique_id"]: body["state_topic"]
        for topic, payload, _ in _published(daemon)
        if topic.startswith("homeassistant/sensor/") and payload is not None
        for body in [json.loads(payload)]
    }
    # Home Assistant finds the history of a sensor by its unique ID.
    assert sensors == {
        "pv_ml_learner_train_last_run_ts": "stats/pv/train",
        "pv_ml_learner_train_duration_s": "stats/pv/train",
        "pv_ml_learner_train_horizon_hours": "stats/pv/train",
        "pv_ml_learner_train_exit_message": "stats/pv/train",
        "pv_ml_learner_infer_last_run_ts": "stats/pv/infer",
        "pv_ml_learner_infer_duration_s": "stats/pv/infer",
        "pv_ml_learner_infer_horizon_hours": "stats/pv/infer",
        "pv_ml_learner_infer_exit_message": "stats/pv/infer",
    }


def test_connecting_clears_the_message_of_an_earlier_version(tmp_path: Path) -> None:
    """Earlier versions left a retained message on ``stats_topic`` itself."""
    daemon = _make_daemon(tmp_path)

    _connect(daemon)

    # An empty retained message removes what the broker stored.
    assert ("stats/pv", None, True) in _published(daemon)


@pytest.mark.parametrize(
    "stats_topic", ["mimir/input/tools/pv_ml_learner", _TRAIN_TRIGGER, _INFER_TRIGGER]
)
def test_a_stats_topic_that_would_start_a_cycle_is_refused(
    tmp_path: Path, stats_topic: str
) -> None:
    """Otherwise the statistics of a training run would start the next one."""
    with pytest.raises(ValueError, match="stats_topic"):
        _make_daemon(tmp_path, stats_topic=stats_topic)
