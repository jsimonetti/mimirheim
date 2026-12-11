"""Deterministic serializations of a configuration without the stored grid energy tax refund.

Used by ``test_stored_energy_feature_off.py`` to prove that adding the feature
left every output of an existing configuration byte-identical. The snapshot
files under ``tests/unit/fixtures/stored_energy_off/`` were produced by running
``serialize_all`` against the code before the feature existed (upstream
f3f56aa); the test runs it against the current code and compares.

This module therefore uses only APIs that existed before the feature. It is a
test helper, not a test module, and is not collected by pytest.

To regenerate the snapshots, check out f3f56aa in a separate worktree and, in
a fresh Python process, put that worktree first on ``sys.path`` before
anything imports ``mimirheim``. Load this file by path with importlib, assert
that ``mimirheim.__file__`` and ``mimirheim.io.mqtt_publisher.__file__`` lie in
that worktree, and write each entry of ``serialize_all`` to the fixtures
directory. Regenerating from the current code would make the test compare the
code with itself.
"""

import json
from datetime import UTC, datetime, tzinfo
from pathlib import Path
from unittest.mock import MagicMock, patch

from mimirheim.config.schema import MimirheimConfig
from mimirheim.core.bundle import DeviceSetpoint, ScheduleStep, SolveBundle, SolveResult
from mimirheim.core.model_builder import build_and_solve, debug_dump
from mimirheim.io import mqtt_publisher
from mimirheim.io.mqtt_publisher import MqttPublisher

_T0 = datetime(2027, 1, 5, 12, 0, tzinfo=UTC)


class _FrozenDatetime(datetime):
    """datetime whose now() is fixed, so status payload timestamps are stable."""

    @classmethod
    def now(cls, tz: tzinfo | None = None) -> datetime:  # type: ignore[override]
        """Return the fixed status timestamp, ignoring ``tz``."""
        return datetime(2027, 1, 5, 12, 0, 41, tzinfo=UTC)


def config() -> MimirheimConfig:
    """Return a configuration with a battery and a PV array, feature unused."""
    return MimirheimConfig.model_validate(
        {
            "mqtt": {"host": "localhost", "client_id": "snapshot"},
            "grid": {"import_limit_kw": 17.0, "export_limit_kw": 17.0},
            "batteries": {
                "home": {
                    "capacity_kwh": 10.0,
                    "min_soc_kwh": 1.0,
                    "charge_segments": [{"power_max_kw": 4.0, "efficiency": 0.95}],
                    "discharge_segments": [{"power_max_kw": 4.0, "efficiency": 0.95}],
                }
            },
            "pv_arrays": {"roof": {"max_power_kw": 5.0}},
            "static_loads": {"base": {}},
        }
    )


def bundle() -> SolveBundle:
    """Return a 4-step bundle with a price spread that makes the battery work."""
    return SolveBundle(
        strategy="minimize_cost",
        solve_time_utc=_T0,
        triggered_at_utc=_T0.replace(second=41),
        horizon_prices=[0.10, 0.30, 0.12, 0.35],
        horizon_export_prices=[0.05, 0.25, 0.06, 0.30],
        horizon_confidence=[1.0] * 4,
        pv_forecast=[1.0, 2.0, 0.5, 0.0],
        base_load_forecast=[0.5, 0.8, 0.6, 1.2],
        static_load_forecasts={"base": [0.5, 0.8, 0.6, 1.2]},
        battery_inputs={"home": {"soc_kwh": 5.0}},
    )


def hand_built_result() -> SolveResult:
    """Return a SolveResult built without the solver."""
    steps = [
        ScheduleStep(
            t=t,
            grid_import_kw=1.0 - 0.25 * t,
            grid_export_kw=0.0,
            devices={
                "home": DeviceSetpoint(kw=-1.0 + 0.5 * t, type="battery", soc_kwh=5.0 + t),
                "roof": DeviceSetpoint(kw=1.0, type="pv"),
            },
        )
        for t in range(2)
    ]
    return SolveResult(
        strategy="minimize_cost",
        solve_time_utc=_T0,
        objective_value=0.1234,
        solve_status="optimal",
        naive_cost_eur=0.5,
        optimised_cost_eur=0.25,
        soc_credit_eur=0.125,
        schedule=steps,
    )


def _mqtt_payloads(result: SolveResult, cfg: MimirheimConfig) -> str:
    client = MagicMock()
    with patch.object(mqtt_publisher, "datetime", _FrozenDatetime):
        publisher = MqttPublisher(client=client, config=cfg)
        publisher.publish_result(result)
        publisher.publish_last_solve_status(result=result, error=None)
    return "\n".join(f"{c.args[0]}\t{c.args[1]}" for c in client.publish.call_args_list)


def serialize_all(tmp: Path) -> dict[str, str]:
    """Serialize a solved and a hand-built result every way mimirheim does.

    Args:
        tmp: Empty directory for the debug dump files.

    Returns:
        Snapshot file name to exact text.
    """
    cfg = config()
    b = bundle()
    solved = build_and_solve(b, cfg)
    hand = hand_built_result()
    out: dict[str, str] = {}
    for name, result in (("solved", solved), ("hand", hand)):
        out[f"{name}_result.json"] = result.model_dump_json(indent=2)
        out[f"{name}_result_python.json"] = json.dumps(result.model_dump(mode="json"), indent=2)
        out[f"{name}_mqtt.txt"] = _mqtt_payloads(result, cfg)
    paths = debug_dump(b, solved, cfg, tmp, max_dumps=5)
    assert paths is not None
    out["dump_input.json"] = paths[0].read_text()
    out["dump_output.json"] = paths[1].read_text()
    return out
