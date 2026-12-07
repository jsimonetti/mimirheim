"""Tests for the grid-origin energy input path.

Covers the payload parser, the MQTT subscription, readiness assembly of the
starting pool, and the bundle field. The input never blocks a solve: a missing,
invalid, future or stale reading degrades to a smaller or empty starting pool.
"""

import logging
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from pydantic import ValidationError

from mimirheim.config.schema import MimirheimConfig
from mimirheim.core.bundle import BatteryInputs, PriceStep, SolveBundle
from mimirheim.core.forecast import floor_to_15min
from mimirheim.core.readiness import ReadinessState
from mimirheim.core.stored_energy import INVALID_READING, GridOriginReading
from mimirheim.io.input_parser import parse_grid_origin_energy
from mimirheim.io.mqtt_client import MqttClient

_POOL_TOPIC = "mimir/input/battery/home/grid_origin_kwh"
_SOC_TOPIC = "mimir/input/battery/home/soc"


def _config(enabled: bool = True, **inputs: object) -> MimirheimConfig:
    battery: dict = {
        "capacity_kwh": 10.0,
        "charge_segments": [{"power_max_kw": 4.0, "efficiency": 1.0}],
        "discharge_segments": [{"power_max_kw": 4.0, "efficiency": 1.0}],
        "inputs": {"soc": {"unit": "kwh"}, **inputs},
    }
    grid: dict = {"import_limit_kw": 25.0, "export_limit_kw": 25.0}
    if enabled:
        battery["stored_energy_tax_refund"] = True
        grid["stored_energy_tax_refund_eur_per_kwh"] = 0.1
    return MimirheimConfig.model_validate(
        {"grid": grid, "mqtt": {"host": "localhost"}, "batteries": {"home": battery}}
    )


def _prices() -> list[PriceStep]:
    now = datetime.now(UTC).replace(minute=0, second=0, microsecond=0)
    return [
        PriceStep(ts=now + timedelta(hours=i), import_eur_per_kwh=0.2, export_eur_per_kwh=0.05)
        for i in range(25)
    ]


def _ready_state(config: MimirheimConfig, soc_kwh: float = 6.0) -> ReadinessState:
    state = ReadinessState(config)
    for topic in config.inputs.prices:
        state.update(topic, _prices())
    state.update(_SOC_TOPIC, soc_kwh)
    return state


def _fresh_ts() -> datetime:
    """A timestamp that stays fresh even if a quarter boundary passes mid-test.

    30 s ahead is inside the 1-minute future tolerance and, if the slot rolls
    over before snapshot(), still not before the new slot start.
    """
    return datetime.now(UTC) + timedelta(seconds=30)


class _Clock:
    """Holds the time the patched readiness ``datetime.now`` returns."""

    current = datetime(2000, 1, 1, tzinfo=UTC)


def _freeze_readiness_clock(monkeypatch: pytest.MonkeyPatch, at: datetime) -> None:
    """Make readiness's ``datetime.now`` return ``_Clock.current``, starting at ``at``."""
    import mimirheim.core.readiness as readiness_module

    class FakeDatetime(datetime):
        @classmethod
        def now(cls, tz: object = None) -> datetime:  # type: ignore[override]
            return _Clock.current

    _Clock.current = at
    monkeypatch.setattr(readiness_module, "datetime", FakeDatetime)


def _payload(kwh: object, ts: object) -> bytes:
    import json

    return json.dumps({"kwh": kwh, "ts": ts}).encode()


# --- parser ---------------------------------------------------------------------


def test_parser_accepts_valid_payload() -> None:
    result = parse_grid_origin_energy(_payload(2.5, "2027-01-05T12:00:00+01:00"))
    assert isinstance(result, GridOriginReading)
    assert result.kwh == 2.5
    assert result.ts == datetime(2027, 1, 5, 11, 0, tzinfo=UTC)


_MALFORMED_PAYLOADS = [
        b"\xff\xfe",
        b"not json",
        b"3.0",
        b"[]",
        b"null",
        b'{"kwh": 1.0}',
        b'{"ts": "2027-01-05T12:00:00Z"}',
        b'{"kwh": 1.0, "ts": "2027-01-05T12:00:00Z", "extra": 1}',
        b'{"kwh": -1.0, "ts": "2027-01-05T12:00:00Z"}',
        b'{"kwh": NaN, "ts": "2027-01-05T12:00:00Z"}',
        b'{"kwh": Infinity, "ts": "2027-01-05T12:00:00Z"}',
        b'{"kwh": "one", "ts": "2027-01-05T12:00:00Z"}',
        b'{"kwh": 1.0, "ts": "2027-01-05T12:00:00"}',
        b'{"kwh": 1.0, "ts": "yesterday"}',
        b'{"kwh": 1.0, "ts": 12}',
        b'{"kwh": 1.0, "ts": 12.5}',
        b'{"kwh": 1.0, "ts": "12"}',
        b'{"kwh": 1.0, "ts": "1767225600"}',
        b'{"kwh": 1' + b"0" * 5000 + b', "ts": "2027-01-05T12:00:00Z"}',
        b'{"kwh": 1.0, "ts": "2027-01-05X12:00:00Z"}',
        b'{"kwh": 1.0, "ts": "2027-01-05 12:00:00Z"}',
        b'{"kwh": 1.0, "ts": "20270105T120000Z"}',
        b'{"kwh": 1.0, "ts": "2027-01-05T12:00:00+00:60"}',
        b'{"kwh": 1.0, "ts": "2027-01-05T12:00:00+24:00"}',
        b"[" * 100000 + b"]" * 100000,
]


@pytest.mark.parametrize("raw", _MALFORMED_PAYLOADS)
def test_parser_returns_sentinel_and_never_raises(raw: bytes) -> None:
    assert parse_grid_origin_energy(raw) is INVALID_READING


# --- MQTT subscription ----------------------------------------------------------


def _client(config: MimirheimConfig, readiness: object) -> MqttClient:
    return MqttClient(config, readiness, MagicMock(), MagicMock(), Path("unused.yaml"))


def test_topic_subscribed_when_enabled() -> None:
    client = _client(_config(), MagicMock(spec=ReadinessState))
    assert client._topic_handlers[_POOL_TOPIC] is parse_grid_origin_energy


def test_custom_topic_subscribed() -> None:
    client = _client(_config(grid_origin_energy="custom/pool"), MagicMock(spec=ReadinessState))
    assert client._topic_handlers["custom/pool"] is parse_grid_origin_energy
    assert _POOL_TOPIC not in client._topic_handlers


def test_topic_not_subscribed_when_disabled() -> None:
    client = _client(_config(enabled=False), MagicMock(spec=ReadinessState))
    assert not any(t.endswith("grid_origin_kwh") for t in client._topic_handlers)


def test_malformed_message_dispatches_sentinel() -> None:
    readiness = MagicMock(spec=ReadinessState)
    client = _client(_config(), readiness)
    msg = MagicMock()
    msg.topic = _POOL_TOPIC
    msg.payload = b"garbage"
    msg.retain = True
    client._on_message(None, None, msg)
    readiness.update.assert_called_once_with(_POOL_TOPIC, INVALID_READING)


# --- readiness ------------------------------------------------------------------


def test_pool_topic_never_blocks_readiness() -> None:
    state = _ready_state(_config())
    assert state.is_ready()


def test_missing_reading_gives_zero_and_warns(caplog: pytest.LogCaptureFixture) -> None:
    state = _ready_state(_config())
    with caplog.at_level(logging.WARNING, logger="mimirheim.readiness"):
        bundle = state.snapshot()
    assert bundle.battery_inputs["home"].grid_origin_kwh == 0.0
    assert "missing" in caplog.text


def test_fresh_reading_is_used() -> None:
    state = _ready_state(_config())
    state.update(_POOL_TOPIC, GridOriginReading(kwh=2.5, ts=_fresh_ts()))
    assert state.snapshot().battery_inputs["home"].grid_origin_kwh == pytest.approx(2.5)


def test_invalid_after_valid_gives_zero() -> None:
    state = _ready_state(_config())
    state.update(_POOL_TOPIC, GridOriginReading(kwh=2.5, ts=_fresh_ts()))
    state.update(_POOL_TOPIC, INVALID_READING)
    assert state.snapshot().battery_inputs["home"].grid_origin_kwh == 0.0


def test_stale_reading_is_reduced(monkeypatch: pytest.MonkeyPatch) -> None:
    slot = floor_to_15min(datetime.now(UTC))
    _freeze_readiness_clock(monkeypatch, slot + timedelta(minutes=1))
    state = _ready_state(_config())
    # 30 minutes unobserved at 4 kW and efficiency 1.0 can drain 2 kWh.
    state.update(_POOL_TOPIC, GridOriginReading(kwh=5.0, ts=slot - timedelta(minutes=30)))
    assert state.snapshot().battery_inputs["home"].grid_origin_kwh == pytest.approx(3.0)


def test_long_outage_gives_zero() -> None:
    state = _ready_state(_config())
    slot = floor_to_15min(datetime.now(UTC))
    state.update(_POOL_TOPIC, GridOriginReading(kwh=5.0, ts=slot - timedelta(hours=3)))
    assert state.snapshot().battery_inputs["home"].grid_origin_kwh == 0.0


def test_future_reading_gives_zero() -> None:
    state = _ready_state(_config())
    future = datetime.now(UTC) + timedelta(minutes=10)
    state.update(_POOL_TOPIC, GridOriginReading(kwh=2.0, ts=future))
    assert state.snapshot().battery_inputs["home"].grid_origin_kwh == 0.0


def test_reading_clipped_to_soc() -> None:
    state = _ready_state(_config(), soc_kwh=1.5)
    state.update(_POOL_TOPIC, GridOriginReading(kwh=4.0, ts=_fresh_ts()))
    assert state.snapshot().battery_inputs["home"].grid_origin_kwh == pytest.approx(1.5)


def test_disabled_battery_has_no_pool_value() -> None:
    state = _ready_state(_config(enabled=False))
    assert state.snapshot().battery_inputs["home"].grid_origin_kwh is None


# --- bundle -------------------------------------------------------------------------


def test_bundle_field_defaults_to_none() -> None:
    assert BatteryInputs(soc_kwh=1.0).grid_origin_kwh is None


@pytest.mark.parametrize("bad", [-0.1, float("nan"), float("inf")])
def test_bundle_field_rejects_invalid(bad: float) -> None:
    with pytest.raises(ValidationError):
        BatteryInputs(soc_kwh=1.0, grid_origin_kwh=bad)


def test_bundle_without_field_serialises_unchanged() -> None:
    dumped = BatteryInputs(soc_kwh=1.0).model_dump(exclude_none=True)
    assert "grid_origin_kwh" not in dumped


# --- build_and_solve boundary ----------------------------------------------------


def _solve_bundle(grid_origin_kwh: float | None) -> SolveBundle:
    return SolveBundle(
        solve_time_utc=datetime(2027, 1, 5, 12, tzinfo=UTC),
        horizon_prices=[0.2] * 4,
        horizon_export_prices=[0.05] * 4,
        horizon_confidence=[1.0] * 4,
        pv_forecast=[0.0] * 4,
        base_load_forecast=[0.5] * 4,
        battery_inputs={"home": BatteryInputs(soc_kwh=5.0, grid_origin_kwh=grid_origin_kwh)},
    )


def test_flagged_battery_without_pool_value_rejected() -> None:
    from mimirheim.core.model_builder import build_and_solve

    with pytest.raises(ValueError, match="grid_origin_kwh"):
        build_and_solve(_solve_bundle(None), _config())


def test_explicit_zero_pool_is_accepted() -> None:
    from mimirheim.core.model_builder import build_and_solve

    assert build_and_solve(_solve_bundle(0.0), _config()).solve_status != "error"


def test_disabled_battery_ignores_pool_value() -> None:
    from mimirheim.core.model_builder import build_and_solve

    with_value = build_and_solve(_solve_bundle(3.0), _config(enabled=False))
    without = build_and_solve(_solve_bundle(None), _config(enabled=False))
    assert with_value.schedule == without.schedule


def test_clip_bundle_keeps_pool_value() -> None:
    from mimirheim.__main__ import _clip_bundle

    clipped = _clip_bundle(_solve_bundle(2.5), max_steps=2)
    assert len(clipped.horizon_prices) == 2
    assert clipped.battery_inputs["home"].grid_origin_kwh == 2.5



# --- real input path and a controlled clock -------------------------------------



def _message(payload: bytes) -> MagicMock:
    msg = MagicMock()
    msg.topic = _POOL_TOPIC
    msg.payload = payload
    msg.retain = True
    return msg


@pytest.mark.parametrize("bad", _MALFORMED_PAYLOADS)
def test_malformed_message_replaces_valid_reading_end_to_end(bad: bytes) -> None:
    config = _config()
    state = _ready_state(config)
    client = _client(config, state)
    client._on_message(None, None, _message(_payload(2.0, _fresh_ts().isoformat())))
    assert state.snapshot().battery_inputs["home"].grid_origin_kwh == pytest.approx(2.0)
    client._on_message(None, None, _message(bad))
    assert state.is_ready()
    assert state.snapshot().battery_inputs["home"].grid_origin_kwh == 0.0


def test_retained_message_seeds_fresh_state_on_restart() -> None:
    config = _config()
    state = _ready_state(config)
    client = _client(config, state)
    client._on_message(None, None, _message(_payload(1.5, _fresh_ts().isoformat())))
    assert state.snapshot().battery_inputs["home"].grid_origin_kwh == pytest.approx(1.5)


def test_outage_ages_from_fresh_to_stale_to_zero(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    start = floor_to_15min(datetime.now(UTC))
    _freeze_readiness_clock(monkeypatch, start + timedelta(minutes=1))
    state = _ready_state(_config())
    state.update(_POOL_TOPIC, GridOriginReading(kwh=3.0, ts=start))

    with caplog.at_level(logging.WARNING, logger="mimirheim.readiness"):
        assert state.snapshot().battery_inputs["home"].grid_origin_kwh == pytest.approx(3.0)
        assert "stale" not in caplog.text

        # Next quarter, no new reading: 4 kW for 0.25 h may have drained 1 kWh.
        _Clock.current = start + timedelta(minutes=16)
        assert state.is_ready()
        assert state.snapshot().battery_inputs["home"].grid_origin_kwh == pytest.approx(2.0)
        assert "stale" in caplog.text

        # An hour later the whole pool could have been exported.
        _Clock.current = start + timedelta(minutes=61)
        assert state.is_ready()
        assert state.snapshot().battery_inputs["home"].grid_origin_kwh == 0.0
