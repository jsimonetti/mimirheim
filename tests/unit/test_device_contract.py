"""The device contract gives the same answers as the code that names device types.

Solves every golden scenario once and asks the devices for what the central
code in ``model_builder`` also works out. ``tests/validator/rules/costs.py``
holds an independent calculation of the same costs, and ACC-01 compares it with
the central code, so the two together show that the contract is right.

Both sides use the same solve, so it does not matter which of several equally
good schedules the solver returns. ``tests/scenarios/test_coverage.py`` makes
sure that every device type has a scenario.
"""

from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from mimirheim.config.schema import (
    BatteryConfig,
    CombiHeatPumpConfig,
    EfficiencyBreakpoint,
    MimirheimConfig,
    ThermalBoilerConfig,
)
from mimirheim.core.bundle import SolveBundle, SolveResult
from mimirheim.core.context import ModelContext
from mimirheim.core.model_builder import build_and_solve
from mimirheim.core.objective import ObjectiveBuilder
from mimirheim.core.solver_backend import CBCSolverBackend
from mimirheim.devices.battery import Battery
from mimirheim.devices.combi_heat_pump import CombiHeatPumpDevice
from mimirheim.devices.contract import Device
from mimirheim.devices.thermal_boiler import ThermalBoilerDevice
from tests.golden import load_scenario

SCENARIOS = sorted(p.parent for p in (Path(__file__).parents[1] / "scenarios").glob("*/input.json"))
STEP_HOURS = 0.25
TANK = {"volume_liters": 200.0, "setpoint_c": 60.0, "cooling_rate_k_per_hour": 0.1}


def solve_and_keep_devices(
    bundle: SolveBundle, config: MimirheimConfig
) -> tuple[SolveResult, ModelContext, list[Device]]:
    """Solve, and also return the devices of that solve."""
    seen: list[tuple[ModelContext, list[Device]]] = []
    build = ObjectiveBuilder.build

    def recording(self: ObjectiveBuilder, ctx: ModelContext, devices: list[Any], *rest: Any) -> float:
        seen.append((ctx, devices))
        return build(self, ctx, devices, *rest)

    with patch.object(ObjectiveBuilder, "build", recording):
        result = build_and_solve(bundle, config)
    [(ctx, devices)] = seen
    return result, ctx, devices


def assert_same_costs(bundle: SolveBundle, config: MimirheimConfig) -> SolveResult:
    """Compare the contract with the result of the same solve, and return that result."""
    result, ctx, devices = solve_and_keep_devices(bundle, config)
    assert result.schedule

    types = {device.name: device.setpoint_type for device in devices}
    assert all({n: s.type for n, s in step.devices.items()} == types for step in result.schedule)

    average_price = sum(bundle.horizon_prices) / len(bundle.horizon_prices)
    credit = sum(
        average_price
        * (ctx.solver.var_value(stored.final_kwh) - stored.initial_kwh)
        * stored.output_efficiency
        for device in devices
        if (stored := device.stored_energy(ctx)) is not None and stored.initial_kwh is not None
    )
    assert credit == pytest.approx(result.soc_credit_eur, abs=1e-9)

    baselines = [device.baseline_power_kw(ctx) for device in devices]
    naive = 0.0
    for t in ctx.T:
        surplus_kw = sum(power[t] for power in baselines)
        prices = bundle.horizon_prices if surplus_kw < 0 else bundle.horizon_export_prices
        naive -= surplus_kw * prices[t] * STEP_HOURS
    assert naive == pytest.approx(result.naive_cost_eur, abs=1e-6)
    return result


@pytest.mark.parametrize("path", SCENARIOS, ids=lambda path: path.name)
def test_contract_agrees_with_the_central_code(path: Path) -> None:
    assert_same_costs(*load_scenario(path))


@pytest.mark.parametrize("section", ["batteries", "ev_chargers", "hybrid_inverters"])
def test_contract_agrees_on_a_store_that_gains_energy(section: str) -> None:
    """The stores in most scenarios end as they began, so their credit is zero."""
    segments = {
        "charge_segments": [{"power_max_kw": 4.0, "efficiency": 0.9}],
        "discharge_segments": [
            {"power_max_kw": 1.0, "efficiency": 0.7}, {"power_max_kw": 3.0, "efficiency": 0.9}
        ],
    }
    hybrid = {
        "max_charge_kw": 4.0, "max_discharge_kw": 4.0, "max_pv_kw": 4.0,
        "battery_discharge_efficiency": 0.9, "inverter_efficiency": 0.8,
    }
    device = {"capacity_kwh": 10.0} | (hybrid if section == "hybrid_inverters" else segments)
    config = MimirheimConfig.model_validate(
        {
            "mqtt": {"host": "localhost", "client_id": "test"},
            "grid": {"import_limit_kw": 10.0, "export_limit_kw": 10.0},
            section: {"store": device},
        }
    )
    inputs = {
        "batteries": {"battery_inputs": {"store": {"soc_kwh": 4.0}}},
        "ev_chargers": {"ev_inputs": {"store": {"soc_kwh": 4.0, "available": True}}},
        "hybrid_inverters": {
            "hybrid_inverter_inputs": {"store": {"soc_kwh": 4.0, "pv_forecast_kw": [1.0] * 4}}
        },
    }
    bundle = SolveBundle.model_validate(
        {
            "strategy": "minimize_cost",
            "solve_time_utc": "2026-01-01T00:00:00Z",
            "horizon_prices": [0.1, 0.1, 0.3, 0.3],
            "horizon_export_prices": [0.0] * 4,
            "horizon_confidence": [1.0] * 4,
            "pv_forecast": [0.0] * 4,
            "base_load_forecast": [0.0] * 4,
        }
        | inputs[section]
    )
    assert assert_same_costs(bundle, config).soc_credit_eur > 0.1


@pytest.mark.parametrize(
    "device",
    [
        ThermalBoilerDevice("tank", ThermalBoilerConfig(elec_power_kw=2.0, cop=2.0, **TANK)),
        CombiHeatPumpDevice(
            "tank", CombiHeatPumpConfig(elec_power_kw=2.0, cop_dhw=2.0, cop_sh=4.0, **TANK)
        ),
    ],
    ids=["thermal_boiler", "combi_heat_pump"],
)
def test_heat_in_a_tank_is_valued_but_earns_no_credit(device: Device) -> None:
    ctx = ModelContext(CBCSolverBackend(), horizon=2, dt=STEP_HOURS)
    device.add_variables(ctx)
    stored = device.stored_energy(ctx)
    assert stored is not None
    assert stored.initial_kwh is None


def test_an_efficiency_curve_gives_the_average_of_its_points() -> None:
    curve = [
        EfficiencyBreakpoint(power_kw=0.0, efficiency=1.0),
        EfficiencyBreakpoint(power_kw=5.0, efficiency=0.8),
    ]
    config = BatteryConfig(
        capacity_kwh=10.0, charge_efficiency_curve=curve, discharge_efficiency_curve=curve
    )
    battery = Battery("battery", config)
    ctx = ModelContext(CBCSolverBackend(), horizon=1, dt=STEP_HOURS)
    battery.add_variables(ctx)
    stored = battery.stored_energy(ctx)
    assert stored is not None
    assert stored.output_efficiency == pytest.approx(0.9)
