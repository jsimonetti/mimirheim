"""Unit tests for mimirheim/core/bundle.py — SolveBundle, SolveResult, and all per-device input models.

Tests are written before the implementation (TDD). All tests in this file must
fail before bundle.py exists, and all must pass once it is implemented.
"""

from datetime import UTC, datetime, timedelta

import pytest
from pydantic import BaseModel, ValidationError

from mimirheim.core.bundle import (
    BatteryInputs,
    CombiHeatPumpInputs,
    DeferrableWindow,
    DeviceSetpoint,
    EvInputs,
    HybridInverterInputs,
    ScheduleStep,
    SolveBundle,
    SolveResult,
    SpaceHeatingInputs,
    ThermalBoilerInputs,
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _now() -> datetime:
    return datetime.now(UTC)


def _prices(n: int = 96) -> list[float]:
    return [0.25] * n


def _minimal_bundle(**overrides) -> SolveBundle:
    """Construct the smallest valid SolveBundle."""
    kwargs = dict(
        solve_time_utc=_now(),
        horizon_prices=_prices(),
        horizon_export_prices=_prices(),
        horizon_confidence=[1.0] * 96,
        pv_forecast=[0.0] * 96,
        base_load_forecast=[0.5] * 96,
    )
    kwargs.update(overrides)
    return SolveBundle(**kwargs)


# ---------------------------------------------------------------------------
# BatteryInputs
# ---------------------------------------------------------------------------


def test_battery_inputs_valid() -> None:
    bi = BatteryInputs(soc_kwh=5.0)
    assert bi.soc_kwh == 5.0


def test_battery_inputs_negative_soc_rejected() -> None:
    with pytest.raises(ValidationError):
        BatteryInputs(soc_kwh=-1.0)


# ---------------------------------------------------------------------------
# EvInputs
# ---------------------------------------------------------------------------


def test_ev_inputs_valid() -> None:
    ev = EvInputs(
        soc_kwh=20.0,
        available=True,
        window_earliest=_now(),
        window_latest=_now() + timedelta(hours=8),
    )
    assert ev.available is True
    assert ev.soc_kwh == 20.0


def test_ev_inputs_not_plugged() -> None:
    ev = EvInputs(available=False, soc_kwh=0.0)
    assert ev.window_earliest is None
    assert ev.window_latest is None


# ---------------------------------------------------------------------------
# DeferrableWindow
# ---------------------------------------------------------------------------


def test_deferrable_window_valid() -> None:
    w = DeferrableWindow(earliest=_now(), latest=_now() + timedelta(hours=4))
    assert w.latest > w.earliest


# ---------------------------------------------------------------------------
# SolveBundle
# ---------------------------------------------------------------------------


def test_solve_bundle_strategy_defaults_to_minimize_cost() -> None:
    bundle = _minimal_bundle()
    assert bundle.strategy == "minimize_cost"


def test_solve_bundle_valid() -> None:
    bundle = _minimal_bundle()
    assert len(bundle.horizon_prices) == 96
    assert bundle.battery_inputs == {}
    assert bundle.ev_inputs == {}
    assert bundle.deferrable_windows == {}


def test_solve_bundle_with_devices() -> None:
    bundle = _minimal_bundle(
        battery_inputs={"battery_main": BatteryInputs(soc_kwh=8.0)},
        ev_inputs={
            "ev_charger": EvInputs(
                soc_kwh=15.0,
                available=True,
                window_earliest=_now(),
                window_latest=_now() + timedelta(hours=6),
            )
        },
    )
    assert "battery_main" in bundle.battery_inputs
    assert "ev_charger" in bundle.ev_inputs


def test_solve_bundle_one_step_valid() -> None:
    """A SolveBundle with a single price step is accepted (min_length is now 1)."""
    bundle = _minimal_bundle(
        horizon_prices=_prices(n=1),
        horizon_export_prices=_prices(n=1),
        horizon_confidence=[1.0],
        pv_forecast=[0.0],
        base_load_forecast=[0.5],
    )
    assert len(bundle.horizon_prices) == 1


def test_solve_bundle_extra_field_rejected() -> None:
    with pytest.raises(ValidationError):
        _minimal_bundle(unexpected_field="oops")


# ---------------------------------------------------------------------------
# SolveResult, ScheduleStep, DeviceSetpoint
# ---------------------------------------------------------------------------


def test_solve_result_valid() -> None:
    step = ScheduleStep(
        t=0,
        grid_import_kw=1.0,
        grid_export_kw=0.0,
        devices={"battery_main": DeviceSetpoint(kw=-0.5, type="battery")},
    )
    result = SolveResult(
        strategy="minimize_cost",
        objective_value=-0.12,
        solve_status="optimal",
        schedule=[step],
    )
    assert result.solve_status == "optimal"
    assert result.schedule[0].t == 0


def test_solve_result_extra_field_rejected() -> None:
    with pytest.raises(ValidationError):
        SolveResult(
            strategy="minimize_cost",
            objective_value=0.0,
            solve_status="optimal",
            schedule=[],
            unexpected="oops",
        )


def test_device_setpoint_extra_field_rejected() -> None:
    with pytest.raises(ValidationError):
        DeviceSetpoint(kw=1.0, type="battery", unknown=True)


_SERIES = (
    "horizon_prices",
    "horizon_export_prices",
    "horizon_confidence",
    "pv_forecast",
    "base_load_forecast",
)


@pytest.mark.parametrize("steps", [3, 5])
@pytest.mark.parametrize("field", _SERIES)
def test_every_series_covers_the_same_steps(field: str, steps: int) -> None:
    """A shorter one gave an IndexError in the solve, a longer one a shorter plan."""
    data = {"solve_time_utc": _now()} | {name: [0.5] * 4 for name in _SERIES}
    SolveBundle.model_validate(data)
    with pytest.raises(ValidationError, match="steps but horizon_prices has"):
        SolveBundle.model_validate(data | {field: [0.5] * steps})


def test_the_panels_of_a_hybrid_inverter_have_a_forecast_for_every_step() -> None:
    """A longer one is valid: recorded inputs have it, and the solve reads what it needs."""

    def bundle_with(steps: int) -> SolveBundle:
        hybrid = {"soc_kwh": 1.0, "pv_forecast_kw": [1.0] * steps}
        series = {name: [0.5] * 4 for name in _SERIES}
        return SolveBundle.model_validate(
            {"solve_time_utc": _now(), "hybrid_inverter_inputs": {"hybrid": hybrid}} | series
        )

    bundle_with(4)
    bundle_with(6)
    with pytest.raises(ValidationError, match="'hybrid'.* 3 steps but horizon_prices has 4"):
        bundle_with(3)


def test_a_schedule_from_before_the_mode_field_can_still_be_read() -> None:
    """Saved schedules of a combined heat pump have no ``mode``, and reading them adds none."""
    old = '{"kw":-2.0,"type":"combi_heat_pump","soc_kwh":null}'

    setpoint = DeviceSetpoint.model_validate_json(old)

    assert setpoint.mode is None
    assert "mode" not in setpoint.model_dump()


def test_an_unknown_mode_is_rejected() -> None:
    with pytest.raises(ValidationError):
        DeviceSetpoint(kw=-2.0, type="combi_heat_pump", mode="cooling")


# ---------------------------------------------------------------------------
# Numbers that are not finite
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), float("-inf")])
@pytest.mark.parametrize(
    ("model", "values", "field"),
    [
        (BatteryInputs, {}, "soc_kwh"),
        (EvInputs, {"available": True}, "soc_kwh"),
        (EvInputs, {"available": True, "soc_kwh": 1.0}, "target_soc_kwh"),
        (HybridInverterInputs, {"pv_forecast_kw": [0.0]}, "soc_kwh"),
        (SpaceHeatingInputs, {}, "heat_needed_kwh"),
        (SpaceHeatingInputs, {"heat_needed_kwh": 0.0}, "current_indoor_temp_c"),
        (CombiHeatPumpInputs, {"heat_needed_kwh": 0.0}, "current_temp_c"),
        (ThermalBoilerInputs, {}, "current_temp_c"),
    ],
)
def test_an_input_that_is_not_finite_is_rejected(
    model: type[BaseModel], values: dict[str, object], field: str, bad: float
) -> None:
    """A bundle also comes from a dump file, which does not pass the MQTT parsers."""
    model.model_validate({**values, field: 1.0})
    with pytest.raises(ValidationError, match="finite"):
        model.model_validate({**values, field: bad})


@pytest.mark.parametrize("field", ["horizon_prices", "horizon_export_prices", "pv_forecast", "base_load_forecast"])
def test_a_series_with_a_value_that_is_not_finite_is_rejected(field: str) -> None:
    """The check covers the values inside a list as well."""
    with pytest.raises(ValidationError, match="finite"):
        _minimal_bundle(**{field: [0.1] * 95 + [float("nan")]})
