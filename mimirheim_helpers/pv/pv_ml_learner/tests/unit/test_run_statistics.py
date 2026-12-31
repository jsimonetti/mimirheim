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

from pv_ml_learner.__main__ import PvLearnerDaemon
from pv_ml_learner.config import PvLearnerConfig

_STATS = "stats/pv"
_TRAIN_TRIGGER = "mimir/input/tools/pv_ml_learner/train"
_INFER_TRIGGER = "mimir/input/tools/pv_ml_learner/infer"


def _make_daemon(tmp_path: Path, stats_topic: str | None = _STATS) -> PvLearnerDaemon:
    model_path = tmp_path / "model.joblib"
    model_path.touch()  # Without a model the daemon starts training on connect.
    config = PvLearnerConfig.model_validate(
        {
            "mqtt": {"host": "localhost"},
            "site": {"latitude": 52.1, "longitude": 5.2},
            "homeassistant": {"db_url": "sqlite:////config/home-assistant_v2.db"},
            "arrays": {
                "main": {
                    "peak_power_kwp": 5.0,
                    "sum_entity_ids": ["sensor.pv_energy"],
                    "model_path": str(model_path),
                    "metadata_path": str(tmp_path / "metadata.json"),
                }
            },
            "storage": {"db_path": str(tmp_path / "pv.db")},
            "training": {},
            "ha_discovery": {"enabled": True, "forecast_sensor": False},
            "stats_topic": stats_topic,
        }
    )
    with patch("helper_common.daemon.mqtt.Client"):
        return PvLearnerDaemon(config, tmp_path / "config.yaml")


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

    def train(client: object) -> int:
        clock.seconds += 90.0
        return 48

    with (
        patch.object(daemon, "run_training_cycle", train),
        patch.object(daemon, "run_inference_cycle", return_value=24),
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
    (tmp_path / "model.joblib").unlink()

    def predict(client: object) -> int:
        clock.seconds += 90.0
        return 48

    # The training itself is real up to its data sources, so that the prediction
    # it ends with takes part.
    with (
        patch.object(daemon, "_ingest_array_actuals"),
        patch("pv_ml_learner.__main__.fetch_weather_history_ranges", return_value=[]),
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
    (tmp_path / "model.joblib").unlink()

    with patch.object(daemon, "run_training_cycle", side_effect=RuntimeError("no data")):
        _connect(daemon)

    [(topic, stats)] = _stats_messages(daemon)
    assert topic == "stats/pv/train"
    assert stats["success"] is False
    assert stats["horizon_hours"] is None
    assert "RuntimeError: no data" in caplog.text


def test_connecting_with_a_model_reports_no_run(tmp_path: Path) -> None:
    daemon = _make_daemon(tmp_path)

    with patch.object(daemon, "run_training_cycle") as train:
        _connect(daemon)

    train.assert_not_called()
    assert _stats_messages(daemon) == []


def test_no_statistics_without_a_stats_topic(tmp_path: Path, clock: SimpleNamespace) -> None:
    daemon = _make_daemon(tmp_path, stats_topic=None)

    with patch.object(daemon, "run_inference_cycle", return_value=24):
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
