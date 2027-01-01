"""What the device contract says about stored energy.

The rest of the contract has no test here: every solve goes through it, and
ACC-01 in ``tests/validator/rules/costs.py`` recomputes the costs on its own.
"""

from typing import Any

import pytest

from mimirheim.config.schema import BatteryConfig, EfficiencyBreakpoint, MimirheimConfig
from mimirheim.core.bundle import SolveBundle
from mimirheim.core.context import ModelContext
from mimirheim.core.model_builder import build_and_solve
from mimirheim.core.solver_backend import HighsSolverBackend
from mimirheim.devices.battery import Battery

STEP_HOURS = 0.25


@pytest.mark.parametrize(
    ("section", "field", "device", "inputs"),
    [
        ("thermal_boilers", "thermal_boiler_inputs", {"cop": 2.0}, {}),
        (
            "combi_heat_pumps",
            "combi_hp_inputs",
            {"cop_dhw": 2.0, "cop_sh": 4.0},
            {"heat_needed_kwh": 0.0},
        ),
    ],
)
def test_heat_in_a_tank_is_valued_but_earns_no_credit(
    section: str, field: str, device: dict[str, Any], inputs: dict[str, Any]
) -> None:
    """The tank needs no heat, but it is cheap now, so the solver stores some.

    A step of 2 kW with a COP of 2 is 1 kWh of heat, or 4.3 K in 200 litres. The
    electricity costs 0.10 EUR/kWh, and the average price is 0.30 EUR/kWh.
    """
    tank = {
        "volume_liters": 200.0,
        "setpoint_c": 60.0,
        "min_temp_c": 40.0,
        "cooling_rate_k_per_hour": 0.0,
        "elec_power_kw": 2.0,
        "min_run_steps": 1,
    }
    config = MimirheimConfig.model_validate(
        {
            "mqtt": {"host": "localhost", "client_id": "test"},
            "grid": {"import_limit_kw": 10.0, "export_limit_kw": 10.0},
            section: {"tank": tank | device},
        }
    )
    bundle = SolveBundle.model_validate(
        {
            "strategy": "minimize_cost",
            "solve_time_utc": "2026-01-01T00:00:00Z",
            "horizon_prices": [0.1, 0.5],
            "horizon_export_prices": [0.0, 0.0],
            "horizon_confidence": [1.0, 1.0],
            "pv_forecast": [0.0, 0.0],
            "base_load_forecast": [0.0, 0.0],
            field: {"tank": {"current_temp_c": 50.0} | inputs},
        }
    )
    result = build_and_solve(bundle, config)
    assert [step.devices["tank"].kw for step in result.schedule] == pytest.approx([-2.0, 0.0])
    assert result.optimised_cost_eur == pytest.approx(2.0 * STEP_HOURS * 0.1)
    assert result.soc_credit_eur == 0.0


def test_an_efficiency_curve_is_weighted_by_power() -> None:
    """The same battery as segments of 1 kW at 0.90 and 4 kW at 0.95: 0.94.

    The point at 0 kW does not count, because no energy flows there.
    """
    curve = [
        EfficiencyBreakpoint(power_kw=0.0, efficiency=0.80),
        EfficiencyBreakpoint(power_kw=1.0, efficiency=0.90),
        EfficiencyBreakpoint(power_kw=5.0, efficiency=0.95),
    ]
    config = BatteryConfig(
        capacity_kwh=10.0, charge_efficiency_curve=curve, discharge_efficiency_curve=curve
    )
    battery = Battery("battery", config)
    ctx = ModelContext(HighsSolverBackend(), horizon=1, dt=STEP_HOURS)
    battery.add_variables(ctx)
    stored = battery.stored_energy(ctx)
    assert stored is not None
    assert stored.output_efficiency == pytest.approx(0.94)
