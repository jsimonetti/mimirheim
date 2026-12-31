"""Unit tests for the solve loop in ``mimirheim.__main__.main``.

Each test runs ``main()`` itself with real configuration, solving, publishing
and dumping. Two things are replaced: the paho client, which records what is
published, and ``MqttClient``, which hands the loop a fixed list of bundles and
then requests a restart, so that the loop ends without waiting.
"""

from __future__ import annotations

import json
import logging
import sys
import threading
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
import yaml
from paho.mqtt.client import MQTTMessageInfo

import mimirheim.__main__ as entry_point
from mimirheim.config.schema import MimirheimConfig
from mimirheim.core.bundle import SolveBundle, SolveResult
from mimirheim.core.solver_backend import CBCSolverBackend

STATUS_TOPIC = "mimir/status/last_solve"
AVAILABILITY_TOPIC = "mimir/status/availability"
NOTIFY_TOPIC = "mimir/status/dump_available"
SLOT = datetime(2026, 4, 2, 14, 0, tzinfo=UTC)


class FakePaho:
    """Records published messages. ``on_publish`` may raise to fail a publish."""

    def __init__(self) -> None:
        self.messages: list[tuple[str, Any]] = []
        self.on_publish: Callable[[str], None] = lambda topic: None
        # The inputs of the running program, for a message that arrives during a solve.
        self.readiness: Any = None

    def publish(self, topic: str, payload: Any = None, **_kwargs: Any) -> MQTTMessageInfo:
        self.on_publish(topic)
        self.messages.append((topic, payload))
        delivered = MQTTMessageInfo(len(self.messages))
        delivered._set_as_published()
        return delivered

    def statuses(self) -> list[str]:
        """Return the ``status`` field of each last-solve message, in order."""
        return [json.loads(p)["status"] for t, p in self.messages if t == STATUS_TOPIC]

    def notifications(self) -> int:
        """Return how many dump-available notifications were published."""
        return sum(t == NOTIFY_TOPIC for t, _ in self.messages)


def _bundle(minute: int, load_kw: float = 1.0) -> SolveBundle:
    """Return a four-step bundle triggered ``minute`` minutes into the slot."""
    return SolveBundle(
        solve_time_utc=SLOT,
        triggered_at_utc=SLOT + timedelta(minutes=minute),
        horizon_prices=[0.25] * 4,
        horizon_export_prices=[0.10] * 4,
        horizon_confidence=[1.0] * 4,
        pv_forecast=[0.0] * 4,
        base_load_forecast=[load_kw] * 4,
        static_load_forecasts={"base_load": [load_kw] * 4},
    )


@pytest.fixture
def client() -> FakePaho:
    return FakePaho()


@pytest.fixture
def run_loop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, client: FakePaho
) -> Callable[..., None]:
    """Return a function that runs ``main()`` over the given bundles."""

    def _run(
        *bundles: SolveBundle,
        debug_dir: Path = tmp_path / "debug",
        reporting_dir: Path = tmp_path / "reporting",
        solver: dict[str, Any] | None = None,
        sections: dict[str, Any] | None = None,
    ) -> None:
        config_path = tmp_path / "mimirheim.yaml"
        config_path.write_text(
            yaml.safe_dump(
                {
                    "mqtt": {"host": "localhost", "client_id": "mimir"},
                    "grid": {"import_limit_kw": 5.0, "export_limit_kw": 5.0},
                    "outputs": {
                        "last_solve": STATUS_TOPIC,
                        "availability": AVAILABILITY_TOPIC,
                    },
                    "static_loads": {"base_load": {}},
                    "solver": solver or {},
                    "debug": {"enabled": True, "dump_dir": str(debug_dir)},
                    "reporting": {
                        "enabled": True,
                        "dump_dir": str(reporting_dir),
                        "notify_topic": NOTIFY_TOPIC,
                    },
                    **(sections or {}),
                }
            )
        )
        pending = list(bundles)

        class FakeMqttClient:
            def __init__(
                self, *, solve_queue: Any, on_restart_requested: Any, readiness: Any, **_: Any
            ) -> None:
                client.readiness = readiness
                self._queue = solve_queue
                self._stop_loop = on_restart_requested

            def start(self) -> None:
                def _get(timeout: float) -> SolveBundle:
                    if not pending:
                        self._stop_loop()
                        raise entry_point.queue.Empty
                    return pending.pop(0)

                self._queue.get = _get

            def stop(self) -> None:
                pass

        for name in ("MQTT_HOST", "MQTT_PORT", "MQTT_USERNAME", "MQTT_PASSWORD", "MQTT_PREFIX"):
            monkeypatch.delenv(name, raising=False)
        monkeypatch.setattr(sys, "argv", ["mimirheim", "--config", str(config_path)])
        with (
            patch.object(entry_point, "MqttClient", FakeMqttClient),
            patch.object(entry_point, "_build_paho_client", return_value=client),
            patch.object(entry_point.signal, "signal"),
        ):
            entry_point.main()
        assert pending == []

    return _run


@pytest.fixture
def unusable_dir(tmp_path: Path) -> Path:
    """A directory path that cannot be created, because its parent is a file."""
    blocker = tmp_path / "blocker"
    blocker.write_text("")
    return blocker / "dumps"


def _tracebacks(caplog: pytest.LogCaptureFixture) -> list[type[BaseException]]:
    """Return the exception type of each ERROR record that has a traceback."""
    return [
        r.exc_info[0]
        for r in caplog.records
        if r.levelno == logging.ERROR and r.exc_info and r.exc_info[0]
    ]


def test_status_then_dump_then_reporting(
    run_loop: Callable[..., None], client: FakePaho, tmp_path: Path
) -> None:
    """The status goes out before the dump, and the notification comes last."""
    seen: list[tuple[str, int, int]] = []

    def _record(topic: str) -> None:
        if topic in (STATUS_TOPIC, NOTIFY_TOPIC):
            counts = [len(list((tmp_path / d).glob("*"))) for d in ("debug", "reporting")]
            seen.append((topic, *counts))

    client.on_publish = _record

    run_loop(_bundle(1))

    # A dump is a pair of files.
    assert seen == [(STATUS_TOPIC, 0, 0), (NOTIFY_TOPIC, 2, 2)]


def test_failing_status_publish_does_not_stop_the_loop(
    run_loop: Callable[..., None],
    client: FakePaho,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The dump and the reporting step still run, and so does the next solve."""
    failures = [RuntimeError("broker gone")]

    def _fail_first_status(topic: str) -> None:
        if topic == STATUS_TOPIC and failures:
            raise failures.pop()

    client.on_publish = _fail_first_status

    run_loop(_bundle(1), _bundle(2))

    assert _tracebacks(caplog) == [RuntimeError]
    assert client.statuses() == ["ok"]
    assert len(list((tmp_path / "debug").glob("*_input.json"))) == 2
    assert client.notifications() == 2


def test_failing_debug_dump_does_not_stop_the_loop(
    run_loop: Callable[..., None],
    client: FakePaho,
    unusable_dir: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The status and the notification go out for both solves."""
    run_loop(_bundle(1), _bundle(2), debug_dir=unusable_dir)

    assert _tracebacks(caplog) == [NotADirectoryError] * 2
    assert client.statuses() == ["ok", "ok"]
    assert client.notifications() == 2


def test_failing_reporting_step_does_not_stop_the_loop(
    run_loop: Callable[..., None],
    client: FakePaho,
    tmp_path: Path,
    unusable_dir: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The status and the debug dump are produced for both solves."""
    run_loop(_bundle(1), _bundle(2), reporting_dir=unusable_dir)

    assert _tracebacks(caplog) == [NotADirectoryError] * 2
    assert client.statuses() == ["ok", "ok"]
    assert len(list((tmp_path / "debug").glob("*_input.json"))) == 2
    assert client.notifications() == 0


@pytest.fixture
def no_plan_above_5_kw(monkeypatch: pytest.MonkeyPatch) -> None:
    """Let the solver find nothing for a load above 5 kW, as when it runs out of time."""
    solve = entry_point.build_and_solve

    def _solve(bundle: SolveBundle, config: MimirheimConfig) -> SolveResult:
        if max(bundle.base_load_forecast) <= 5.0:
            return solve(bundle, config)
        with monkeypatch.context() as patch:
            patch.setattr(CBCSolverBackend, "solve", lambda self, *args, **options: "infeasible")
            return solve(bundle, config)

    monkeypatch.setattr(entry_point, "build_and_solve", _solve)


@pytest.mark.usefixtures("no_plan_above_5_kw")
def test_infeasible_solve_is_logged_with_the_bundle_timestamp(
    run_loop: Callable[..., None], client: FakePaho, caplog: pytest.LogCaptureFixture
) -> None:
    """The next solve still runs."""
    run_loop(_bundle(7, load_kw=9.0), _bundle(8))

    errors = [
        r.getMessage()
        for r in caplog.records
        if r.name == "mimirheim" and r.levelno == logging.ERROR
    ]
    assert len(errors) == 1
    assert "infeasible" in errors[0]
    assert "2026-04-02T14:07:00+00:00" in errors[0]
    assert client.statuses() == ["error", "ok"]


_START_TOPIC = "mimir/output/deferrable/washer/recommended_start"
_WASHER = {"deferrable_loads": {"washer": {"power_profile": [2.0, 2.0]}}}


def _washer_bundle(
    minute: int, load_kw: float = 1.0, start: datetime | None = None
) -> SolveBundle:
    """Return a bundle with an open window for the washer, or with a published start."""
    window = {"earliest": SLOT, "latest": SLOT + timedelta(hours=1)}
    bundle = _bundle(minute, load_kw).model_dump() | {"deferrable_windows": {"washer": window}}
    if start is not None:
        bundle["deferrable_start_times"] = {"washer": start}
    return SolveBundle.model_validate(bundle)


def _starts(client: FakePaho) -> list[str]:
    return [payload for topic, payload in client.messages if topic == _START_TOPIC]


@pytest.mark.rule("DL-04")
def test_the_recommended_start_goes_when_the_appliance_no_longer_fits(
    run_loop: Callable[..., None], client: FakePaho
) -> None:
    """A load of 4 kW leaves 1 kW of the connection, and the washer needs 2 kW."""
    run_loop(_washer_bundle(1), _washer_bundle(2, load_kw=4.0), sections=_WASHER)
    first, second = _starts(client)
    assert first.startswith("2026-04-02T14:") and second == ""


@pytest.mark.usefixtures("no_plan_above_5_kw")
def test_the_recommended_start_stays_after_a_failed_solve(
    run_loop: Callable[..., None], client: FakePaho
) -> None:
    """The last schedule stays, and it still contains the run."""
    run_loop(_washer_bundle(1), _washer_bundle(2, load_kw=9.0), sections=_WASHER)
    assert client.statuses() == ["ok", "error"]
    [start] = _starts(client)
    assert start.startswith("2026-04-02T14:")


@pytest.mark.rule("DL-06")
def test_the_recommended_start_of_a_running_appliance_stays(
    run_loop: Callable[..., None], client: FakePaho
) -> None:
    run_loop(_washer_bundle(1), _washer_bundle(2, start=SLOT), sections=_WASHER)
    assert len(_starts(client)) == 1


@pytest.mark.rule("DL-06")
def test_a_start_that_is_committed_during_the_solve_keeps_the_recommendation(
    run_loop: Callable[..., None], client: FakePaho, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The schedule leaves the washer out, because it does not know about the start yet."""
    solve = entry_point.build_and_solve

    def _solve(*args: Any, **kwargs: Any) -> Any:
        client.readiness.update("mimir/input/deferrable/washer/committed_start", SLOT)
        return solve(*args, **kwargs)

    monkeypatch.setattr(entry_point, "build_and_solve", _solve)
    run_loop(_washer_bundle(2, load_kw=4.0), sections=_WASHER)
    assert client.statuses() == ["ok"]
    assert _starts(client) == []


@pytest.mark.usefixtures("no_plan_above_5_kw")
def test_a_solve_without_a_schedule_is_still_reported(
    run_loop: Callable[..., None], client: FakePaho, tmp_path: Path
) -> None:
    """The reporter reads from these files whether a car was unplugged."""
    run_loop(_bundle(7, load_kw=9.0))

    assert client.statuses() == ["error"]
    [output] = (tmp_path / "reporting").glob("*_output.json")
    assert json.loads(output.read_text())["schedule"] == []
    assert len(list((tmp_path / "reporting").glob("*_input.json"))) == 1
    assert client.notifications() == 1


def test_failure_after_the_solve_still_dumps_what_was_solved(
    run_loop: Callable[..., None],
    client: FakePaho,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The result of the last step that succeeded is kept when a later step raises."""

    def _fail(*_args: Any) -> None:
        raise RuntimeError("no enforcer")

    monkeypatch.setattr(entry_point, "assign_control_authority", _fail)

    run_loop(_bundle(1), _bundle(2))

    assert client.statuses() == ["error", "error"]
    dumps = sorted((tmp_path / "debug").glob("*_output.json"))
    assert [len(json.loads(d.read_text())["schedule"]) for d in dumps] == [4, 4]


@dataclass
class _Exit:
    """What the world looked like when the watchdog ended the process."""

    code: int
    statuses: list[str]
    last_message: tuple[str, Any] | None


@pytest.fixture
def exits(monkeypatch: pytest.MonkeyPatch, client: FakePaho) -> list[_Exit]:
    """Make the first solve hang until the process would have ended, and record that end.

    The time that a solve may take is set to a fraction of a second.
    """
    ended = threading.Event()
    recorded: list[_Exit] = []

    def _exit(code: int) -> None:
        last = client.messages[-1] if client.messages else None
        recorded.append(_Exit(code, client.statuses(), last))
        ended.set()

    def _hang(*_args: Any) -> None:
        assert ended.wait(10.0), "the watchdog did not end the process"
        raise RuntimeError("the test goes on after the end of the process")

    monkeypatch.setattr(entry_point.os, "_exit", _exit)
    monkeypatch.setattr(entry_point, "build_and_solve", _hang)
    monkeypatch.setattr(entry_point, "_longest_solve_seconds", lambda _limit: 0.1)
    return recorded


def test_hanging_solve_is_reported_and_ends_the_process(
    run_loop: Callable[..., None], exits: list[_Exit], caplog: pytest.LogCaptureFixture
) -> None:
    """The log and the retained status say what happened before the process ends."""
    run_loop(_bundle(7))

    assert exits == [_Exit(70, ["error"], (AVAILABILITY_TOPIC, "offline"))]
    first_error = next(r.getMessage() for r in caplog.records if r.levelno == logging.ERROR)
    assert "2026-04-02T14:07:00+00:00" in first_error
    assert "59" in first_error  # the configured limit


def test_process_ends_when_the_hanging_solve_cannot_be_reported(
    run_loop: Callable[..., None],
    client: FakePaho,
    exits: list[_Exit],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A publish that never returns does not keep the process alive."""
    monkeypatch.setattr(entry_point, "_REPORT_SECONDS", 0.1)

    def _block(_topic: str) -> None:
        if not exits:
            threading.Event().wait(10.0)

    client.on_publish = _block

    run_loop(_bundle(1))

    assert [e.code for e in exits] == [70]


def test_process_ends_when_reporting_the_hanging_solve_fails(
    run_loop: Callable[..., None], client: FakePaho, exits: list[_Exit]
) -> None:
    """A failed publish skips neither the next message nor the end."""

    def _fail(topic: str) -> None:
        if topic == STATUS_TOPIC and not exits:
            raise RuntimeError("broker gone")

    client.on_publish = _fail

    run_loop(_bundle(1))

    assert exits == [_Exit(70, [], (AVAILABILITY_TOPIC, "offline"))]


def test_finished_solve_leaves_no_watchdog_behind(
    run_loop: Callable[..., None], client: FakePaho
) -> None:
    """A watchdog that outlives its solve would end a healthy process later."""
    before = set(threading.enumerate())

    run_loop(_bundle(1), _bundle(2))

    assert client.statuses() == ["ok", "ok"]
    for thread in set(threading.enumerate()) - before:
        thread.join(5.0)
        assert not thread.is_alive()


@pytest.mark.parametrize("limit", [0.5, 59.0, 600.0])
def test_slow_solves_are_not_taken_for_a_hang(limit: float) -> None:
    """One cycle has at most 8 runs of CBC, and each can take a harmless 10 s too long."""
    assert entry_point._longest_solve_seconds(limit) > 2 * (limit + 8 * 10)


def test_unlimited_solve_time_is_accepted(
    run_loop: Callable[..., None], client: FakePaho, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The configuration has no highest time limit, and a thread cannot wait forever."""
    failures: list[Any] = []
    monkeypatch.setattr(threading, "excepthook", failures.append)

    run_loop(_bundle(1), solver={"time_limit_seconds": 1e300})

    assert client.statuses() == ["ok"]
    assert failures == []


NO_EXPORT = {"constraints": {"max_export_kw": 0.0}}
_SEGMENT = [{"power_max_kw": 5.0, "efficiency": 0.95}]
_STORAGE = {"capacity_kwh": 10.0, "charge_segments": _SEGMENT, "discharge_segments": _SEGMENT}
# The device types that can have closed-loop control, and the setting that enables it.
CLOSED_LOOP: dict[str, tuple[dict[str, Any], dict[str, bool]]] = {
    "batteries": (_STORAGE, {"zero_exchange": True}),
    "ev_chargers": (_STORAGE, {"zero_exchange": True, "v2h": True}),
    "pv_arrays": ({"max_power_kw": 5.0}, {"zero_export": True}),
    "hybrid_inverters": (
        {"capacity_kwh": 10.0, "max_charge_kw": 5.0, "max_discharge_kw": 5.0, "max_pv_kw": 5.0},
        {"zero_exchange": True},
    ),
}


def _zero_export_warnings(caplog: pytest.LogCaptureFixture) -> list[str]:
    """Return the startup warnings about export that no device can prevent."""
    return [
        r.getMessage()
        for r in caplog.records
        if r.levelno == logging.WARNING and "max_export_kw" in r.getMessage()
    ]


@pytest.mark.parametrize("section", CLOSED_LOOP)
def test_warns_once_when_no_device_can_enforce_zero_export(
    run_loop: Callable[..., None], caplog: pytest.LogCaptureFixture, section: str
) -> None:
    device, _ = CLOSED_LOOP[section]

    run_loop(sections=NO_EXPORT | {section: {"one": device, "two": device}})

    [message] = _zero_export_warnings(caplog)
    assert "one, two" in message


@pytest.mark.parametrize("section", CLOSED_LOOP)
def test_no_zero_export_warning_when_one_device_can_enforce_it(
    run_loop: Callable[..., None], caplog: pytest.LogCaptureFixture, section: str
) -> None:
    device, capabilities = CLOSED_LOOP[section]
    capable = device | {"capabilities": capabilities}
    other = {"plain": CLOSED_LOOP["batteries"][0]}

    run_loop(sections=NO_EXPORT | {"batteries": other} | {section: {"capable": capable}})
    run_loop(sections=NO_EXPORT | {section: {"plain": device, "capable": capable}})

    assert _zero_export_warnings(caplog) == []


@pytest.mark.parametrize("constraints", [{}, {"max_export_kw": None}, {"max_export_kw": 0.1}])
def test_no_zero_export_warning_when_export_is_allowed(
    run_loop: Callable[..., None], caplog: pytest.LogCaptureFixture, constraints: dict[str, Any]
) -> None:
    battery, _ = CLOSED_LOOP["batteries"]

    run_loop(sections={"constraints": constraints, "batteries": {"battery": battery}})

    assert _zero_export_warnings(caplog) == []


def test_no_zero_export_warning_without_a_device_that_could_enforce(
    run_loop: Callable[..., None], caplog: pytest.LogCaptureFixture
) -> None:
    run_loop(sections=NO_EXPORT)

    assert _zero_export_warnings(caplog) == []


def test_solves_do_not_repeat_the_zero_export_warning(
    run_loop: Callable[..., None], client: FakePaho, caplog: pytest.LogCaptureFixture
) -> None:
    pv, _ = CLOSED_LOOP["pv_arrays"]

    run_loop(_bundle(1), _bundle(2), sections=NO_EXPORT | {"pv_arrays": {"roof": pv}})

    assert client.statuses() == ["ok", "ok"]
    assert len(_zero_export_warnings(caplog)) == 1
