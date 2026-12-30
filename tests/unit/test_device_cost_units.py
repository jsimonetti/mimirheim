"""Device costs must weigh against energy prices at their configured rate.

Energy cost enters the objective as price times power, without the step length
``dt``. A device cost that is multiplied by ``dt`` and added as it stands is
therefore four times too weak at the 15-minute step. Each half looks correct on
its own, so these tests check the two together, through ``build_and_solve``:

- The objective grows by exactly the configured cost, for every device type.
- Storage stops cycling where the wear cost overtakes the price spread.

They do not cover the physical constraints of the devices.
"""

from typing import Any

import pytest

from mimirheim.config.schema import MimirheimConfig
from mimirheim.core.bundle import SolveBundle, SolveResult
from mimirheim.core.model_builder import build_and_solve

_DT = 0.25
_STEPS = 8
# Strictly rising, so that every device has one best moment to run.
_RISING = [round(0.10 + 0.01 * t, 2) for t in range(_STEPS)]
# 0.10 EUR/kWh between the cheap and the expensive half.
_SPREAD = [0.10] * 4 + [0.20] * 4

_BATTERY = {
    "capacity_kwh": 5.0,
    "min_soc_kwh": 0.0,
    "charge_segments": [{"power_max_kw": 3.0, "efficiency": 1.0}],
    "discharge_segments": [{"power_max_kw": 3.0, "efficiency": 1.0}],
}
_HYBRID = {
    "capacity_kwh": 5.0,
    "min_soc_kwh": 0.0,
    "max_charge_kw": 3.0,
    "max_discharge_kw": 3.0,
    "max_pv_kw": 1.0,
    "battery_charge_efficiency": 1.0,
    "battery_discharge_efficiency": 1.0,
    "inverter_efficiency": 1.0,
}
_TANK = {
    "elec_power_kw": 2.0,
    "volume_liters": 200.0,
    "setpoint_c": 55.0,
    "min_temp_c": 45.0,
    "cooling_rate_k_per_hour": 2.0,
    "min_run_steps": 0,
}

# Config section, device config, bundle section, device inputs.
_STORAGE: dict[str, tuple[str, dict[str, Any], str, dict[str, Any]]] = {
    "battery": ("batteries", _BATTERY, "battery_inputs", {"soc_kwh": 0.0}),
    "ev": (
        "ev_chargers",
        {**_BATTERY, "capabilities": {"v2h": True}},
        "ev_inputs",
        {"soc_kwh": 0.0, "available": True},
    ),
    "hybrid_inverter": (
        "hybrid_inverters",
        _HYBRID,
        "hybrid_inverter_inputs",
        {"soc_kwh": 0.0, "pv_forecast_kw": [0.0] * _STEPS},
    ),
}
_ALL = _STORAGE | {
    "thermal_boiler": (
        "thermal_boilers",
        _TANK,
        "thermal_boiler_inputs",
        {"current_temp_c": 46.0},
    ),
    "space_heating": (
        "space_heating_hps",
        {"elec_power_kw": 2.0, "cop": 4.0, "min_run_steps": 0},
        "space_heating_inputs",
        {"heat_needed_kwh": 4.0},
    ),
    "combi_heat_pump": (
        "combi_heat_pumps",
        {**_TANK, "cop_dhw": 2.5, "cop_sh": 4.0},
        "combi_hp_inputs",
        {"current_temp_c": 50.0, "heat_needed_kwh": 4.0},
    ),
}


def _solve(
    case: tuple[str, dict[str, Any], str, dict[str, Any]],
    prices: list[float],
    strategy: str = "minimize_cost",
    **extra: float,
) -> SolveResult:
    """Solve a house with a 1 kW load and one device, with ``extra`` config set."""
    section, device, inputs_section, inputs = case
    config = MimirheimConfig.model_validate({
        "mqtt": {"host": "localhost", "client_id": "test"},
        "grid": {"import_limit_kw": 20.0, "export_limit_kw": 20.0},
        "static_loads": {"house": {}},
        section: {"dev": {**device, **extra}},
    })
    bundle = SolveBundle.model_validate({
        "strategy": strategy,
        "solve_time_utc": "2026-01-01T00:00:00Z",
        "horizon_prices": prices,
        "horizon_export_prices": [0.0] * _STEPS,
        "horizon_confidence": [1.0] * _STEPS,
        "pv_forecast": [0.0] * _STEPS,
        "base_load_forecast": [1.0] * _STEPS,
        inputs_section: {"dev": inputs},
    })
    result = build_and_solve(bundle, config)
    assert result.solve_status == "optimal"
    return result


def _throughput_kwh(result: SolveResult) -> float:
    return sum(abs(step.devices["dev"].kw) for step in result.schedule) * _DT


@pytest.mark.parametrize("strategy", ["minimize_cost", "balanced"])
@pytest.mark.parametrize("name", _ALL)
def test_wear_adds_its_cost_in_euros(name: str, strategy: str) -> None:
    """A wear cost raises the objective by wear cost times energy moved.

    The wear cost is small enough to leave the schedule alone, so the whole
    difference between the two objectives is wear. The objective is in EUR/h;
    multiplying by the step length gives EUR.
    """
    wear = 0.001
    without = _solve(_ALL[name], _RISING, strategy)
    with_wear = _solve(_ALL[name], _RISING, strategy, wear_cost_eur_per_kwh=wear)

    energy = _throughput_kwh(with_wear)
    assert energy > 0.5
    assert _throughput_kwh(without) == pytest.approx(energy)
    added_eur = (with_wear.objective_value - without.objective_value) * _DT
    assert added_eur == pytest.approx(wear * energy, rel=1e-3)


@pytest.mark.parametrize("name", _STORAGE)
def test_storage_cycles_only_when_the_spread_pays_for_the_wear(name: str) -> None:
    """Shifting 1 kWh earns 0.10 EUR and moves 2 kWh, so 0.05 EUR/kWh breaks even."""
    below = _solve(_STORAGE[name], _SPREAD, wear_cost_eur_per_kwh=0.045)
    above = _solve(_STORAGE[name], _SPREAD, wear_cost_eur_per_kwh=0.055)

    assert sum(max(s.devices["dev"].kw, 0.0) for s in below.schedule) * _DT == (
        pytest.approx(1.0)
    )
    assert sum(max(s.devices["dev"].kw, 0.0) for s in above.schedule) == (
        pytest.approx(0.0, abs=1e-6)
    )


@pytest.mark.parametrize("name", ["battery", "hybrid_inverter"])
def test_low_soc_penalty_adds_its_cost_in_euros(name: str) -> None:
    """The penalty costs its rate per kWh of deficit per hour.

    The device can barely charge, so it stays 2 kWh short for the whole
    2 hours: 0.01 EUR/kWh/h x 2 kWh x 2 h = 0.04 EUR.
    """
    section, device, inputs_section, inputs = _STORAGE[name]
    slow = (
        {"charge_segments": [{"power_max_kw": 0.0001, "efficiency": 1.0}]}
        if name == "battery"
        else {"max_charge_kw": 0.0001}
    )
    case = (section, {**device, **slow, "optimal_lower_soc_kwh": 2.0}, inputs_section, inputs)

    without = _solve(case, _RISING)
    with_penalty = _solve(case, _RISING, soc_low_penalty_eur_per_kwh_h=0.01)

    added_eur = (with_penalty.objective_value - without.objective_value) * _DT
    assert added_eur == pytest.approx(0.04, rel=1e-3)
