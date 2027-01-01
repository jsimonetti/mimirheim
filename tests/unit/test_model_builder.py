"""Unit tests for mimirheim/core/model_builder.py — naive and optimised cost helpers.

The cost functions are called without a solve. Where they need a device, it is
a real one, and ``_PlannedCharge`` stands in for the solution. The other tests
go through build_and_solve.
"""

from datetime import datetime, timedelta, timezone
from typing import Any

import pytest

from mimirheim.config.schema import MimirheimConfig
from mimirheim.core.bundle import (
    BatteryInputs,
    DeferrableWindow,
    DeviceSetpoint,
    EvInputs,
    HybridInverterInputs,
    SolveBundle,
    SolveResult,
)
from mimirheim.core.model_builder import (
    _compute_naive_cost,
    _compute_soc_credit,
    build_and_solve,
)
from mimirheim.core.context import ModelContext
from mimirheim.core.solver_backend import HighsSolverBackend
from mimirheim.devices.contract import Device
from mimirheim.devices.registry import DEVICE_CLASSES
from tests.validator_support import T0, bundle, household


class _PlannedCharge(HighsSolverBackend):
    """Answers every question about the solution with one planned charge in kWh."""

    def __init__(self, charge_kwh: float) -> None:
        super().__init__()
        self.charge_kwh = charge_kwh

    def var_value(self, var: Any) -> float:
        return self.charge_kwh


def _context(horizon: int, final_soc_kwh: float = 0.0) -> ModelContext:
    return ModelContext(_PlannedCharge(final_soc_kwh), horizon=horizon, dt=0.25)


def _devices(bundle: SolveBundle, config: MimirheimConfig, ctx: ModelContext) -> list[Device]:
    """Return the devices of a household, with their inputs."""
    devices = [
        device_class(name, cfg)
        for section, device_class in DEVICE_CLASSES.items()
        for name, cfg in getattr(config, section).items()
    ]
    for device in devices:
        device.add_variables(ctx)
        device.add_constraints_from(ctx, bundle)
    return devices


def _naive_load_kw(
    bundle: SolveBundle, config: MimirheimConfig, name: str, final_soc_kwh: float = 0.0
) -> list[float]:
    """Return what a device draws in the baseline, for a plan that ends with this charge."""
    ctx = _context(len(bundle.horizon_prices), final_soc_kwh)
    [device] = [d for d in _devices(bundle, config, ctx) if d.name == name]
    return [-kw for kw in device.baseline_power_kw(ctx)]


def _credit(bundle: SolveBundle, config: MimirheimConfig, final_soc_kwh: float) -> float:
    """Return the credit for a plan in which every store ends with this charge."""
    ctx = _context(len(bundle.horizon_prices), final_soc_kwh)
    return _compute_soc_credit(bundle, ctx, _devices(bundle, config, ctx))


def _bundle(
    *,
    import_prices: list[float],
    export_prices: list[float],
    pv_forecast: list[float],
    base_load_forecast: list[float],
) -> SolveBundle:
    horizon = len(import_prices)
    return SolveBundle(
        solve_time_utc=datetime(2024, 1, 1, 12, tzinfo=timezone.utc),
        horizon_prices=import_prices,
        horizon_export_prices=export_prices,
        horizon_confidence=[1.0] * horizon,
        pv_forecast=pv_forecast,
        base_load_forecast=base_load_forecast,
    )


def test_naive_cost_no_pv() -> None:
    """base_load=4 kW for 4 steps, no PV, import_price=0.25, dt=0.25. Expected 1.0 EUR.

    Per step: 4 kW × 0.25 h × 0.25 EUR/kWh = 0.25 EUR. Four steps = 1.0 EUR.
    """
    bundle = _bundle(
        import_prices=[0.25, 0.25, 0.25, 0.25],
        export_prices=[0.0, 0.0, 0.0, 0.0],
        pv_forecast=[0.0, 0.0, 0.0, 0.0],
        base_load_forecast=[4.0, 4.0, 4.0, 4.0],
    )
    result = _compute_naive_cost(bundle, _context(4), [])
    assert abs(result - 1.0) < 1e-9


def test_naive_cost_pv_exactly_covers_load() -> None:
    """When PV equals load at every step, no import or export — cost must be 0."""
    bundle = _bundle(
        import_prices=[0.25, 0.25, 0.25, 0.25],
        export_prices=[0.10, 0.10, 0.10, 0.10],
        pv_forecast=[3.0, 3.0, 3.0, 3.0],
        base_load_forecast=[3.0, 3.0, 3.0, 3.0],
    )
    result = _compute_naive_cost(bundle, _context(4), [])
    assert result == 0.0


def test_naive_cost_pv_surplus_credits_export_revenue() -> None:
    """Step 0: base_load=1, pv=3, export_price=0.08. Expected −0.04 EUR (revenue)."""
    bundle = _bundle(
        import_prices=[0.25],
        export_prices=[0.08],
        pv_forecast=[3.0],
        base_load_forecast=[1.0],
    )
    # net = 1 - 3 = -2 kW (exporting). contribution = -2 * 0.08 * 0.25 = -0.04 EUR.
    result = _compute_naive_cost(bundle, _context(1), [])
    assert result < 0, f"Expected negative cost (export revenue), got {result}"
    assert abs(result - (-0.04)) < 1e-9


def test_naive_cost_negative_export_price_adds_to_cost() -> None:
    """Step 0: base_load=0, pv=4, export_price=-0.02. Expected +0.02 EUR (cost to export)."""
    bundle = _bundle(
        import_prices=[0.25],
        export_prices=[-0.02],
        pv_forecast=[4.0],
        base_load_forecast=[0.0],
    )
    # net = 0 - 4 = -4 kW. contribution = -4 * -0.02 * 0.25 = +0.02 EUR.
    result = _compute_naive_cost(bundle, _context(1), [])
    assert result > 0, f"Expected positive cost (negative export price), got {result}"
    assert abs(result - 0.02) < 1e-9


def test_naive_cost_mixed_steps() -> None:
    """Step 0: surplus (pv > load). Step 1: deficit (load > pv). Total equals sum."""
    bundle = _bundle(
        import_prices=[0.25, 0.30],
        export_prices=[0.08, 0.08],
        pv_forecast=[5.0, 1.0],
        base_load_forecast=[2.0, 4.0],
    )
    # Step 0: net = 2 - 5 = -3 kW, export. contribution = -3 * 0.08 * 0.25 = -0.06 EUR.
    # Step 1: net = 4 - 1 = +3 kW, import. contribution = 3 * 0.30 * 0.25 = +0.225 EUR.
    expected = -0.06 + 0.225
    result = _compute_naive_cost(bundle, _context(2), [])
    assert abs(result - expected) < 1e-9


def test_naive_cost_does_not_use_old_max_zero_clip() -> None:
    """The old formula max(0, base_load - pv) clips surplus to zero (no export credit).

    With the corrected formula, a surplus scenario produces a negative cost.
    The old formula would produce 0.0 for this input. Assert the result differs.
    """
    bundle = _bundle(
        import_prices=[0.25],
        export_prices=[0.10],
        pv_forecast=[6.0],
        base_load_forecast=[2.0],
    )
    result = _compute_naive_cost(bundle, _context(1), [])
    old_formula_result = 0.0  # max(0, 2 - 6) * 0.25 * 0.25 = 0
    assert result != old_formula_result, (
        "naive_cost used the old max(0, ...) clip: result is 0 but should be negative"
    )
    assert result < 0


# ---------------------------------------------------------------------------
# DeviceSetpoint.soc_kwh field
# ---------------------------------------------------------------------------


def test_device_setpoint_soc_kwh_defaults_to_none() -> None:
    """DeviceSetpoint.soc_kwh is None when not provided (non-storage devices)."""
    sp = DeviceSetpoint(kw=1.0, type="static_load")
    assert sp.soc_kwh is None


def test_device_setpoint_soc_kwh_accepts_float() -> None:
    """DeviceSetpoint.soc_kwh stores the provided float for storage devices."""
    sp = DeviceSetpoint(kw=-1.5, type="battery", soc_kwh=5.5)
    assert sp.soc_kwh == 5.5


def test_naive_cost_counts_only_what_an_array_can_deliver() -> None:
    """The baseline must not be credited with PV the arrays cannot produce.

    The devices clip the forecast to what the array can deliver. Comparing an
    optimised plan built on 5 kW against a baseline built on the raw 8 kW
    forecast would understate the saving the optimiser found.
    """
    bundle = _bundle(
        import_prices=[0.25, 0.25],
        export_prices=[0.0, 0.0],
        pv_forecast=[8.0, 8.0],
        base_load_forecast=[8.0, 8.0],
    )
    # Without an array the total counts, and covers the load exactly.
    assert _compute_naive_cost(bundle, _context(2), []) == 0.0

    # Clipped to a 5 kW array: 3 kW is imported each step.
    # 3 kW x 0.25 h x 0.25 EUR/kWh = 0.1875 EUR per step.
    config = MimirheimConfig.model_validate(
        {
            "mqtt": {"host": "localhost", "client_id": "test"},
            "grid": {"import_limit_kw": 20.0, "export_limit_kw": 20.0},
            "pv_arrays": {"roof": {"max_power_kw": 5.0}},
        }
    )
    ctx = _context(2)
    clipped = _compute_naive_cost(bundle, ctx, _devices(bundle, config, ctx))
    assert abs(clipped - 0.375) < 1e-9


def test_naive_cost_of_a_staged_array_stops_at_the_highest_register() -> None:
    """End to end: the baseline may not exceed what a staged inverter can deliver.

    max_power_kw is 10.0 but the highest register is 5.0, which the schema
    permits. The forecast is 10.0 kW against a 8.0 kW load, so the deliverable
    5.0 kW leaves 3.0 kW to import each step:
    3.0 kW x 0.25 h x 0.25 EUR/kWh x 4 steps = 0.75 EUR.

    Clipping the baseline to max_power_kw instead would have PV cover the load
    outright and report an export credit. This asserts through build_and_solve
    so that swapping max_deliverable_kw back for max_power_kw fails here.
    """
    horizon = 4
    config = MimirheimConfig.model_validate(
        {
            "mqtt": {"host": "localhost", "client_id": "test"},
            "grid": {"import_limit_kw": 20.0, "export_limit_kw": 20.0},
            "pv_arrays": {
                "roof": {"max_power_kw": 10.0, "production_stages": [0.0, 5.0]},
            },
            "static_loads": {"base": {}},
        }
    )
    bundle = SolveBundle(
        solve_time_utc=datetime(2026, 6, 1, 12, tzinfo=timezone.utc),
        horizon_prices=[0.25] * horizon,
        horizon_export_prices=[0.10] * horizon,
        horizon_confidence=[1.0] * horizon,
        pv_forecast=[10.0] * horizon,
        base_load_forecast=[8.0] * horizon,
        pv_forecasts={"roof": [10.0] * horizon},
    )

    result = build_and_solve(bundle, config)
    assert result.naive_cost_eur == pytest.approx(0.75, abs=1e-9)


def _hybrid_naive_cost(*, hybrid_pv_kw: float, roof_pv_kw: float | None = None) -> float:
    """Solve four steps of a 3 kW load with one hybrid inverter and return
    the naive baseline. Import 0.25 EUR/kWh, export 0.10 EUR/kWh.

    The hybrid's panels peak at 4 kW behind a 0.96 inverter. A plain 1 kW
    roof array is added when ``roof_pv_kw`` is given. The hybrid's forecast
    runs two steps past the horizon, as a published one may: only the
    horizon's steps may count.
    """
    horizon = 4
    raw = {
        "mqtt": {"host": "localhost", "client_id": "test"},
        "grid": {"import_limit_kw": 20.0, "export_limit_kw": 20.0},
        "hybrid_inverters": {
            "hi": {
                "capacity_kwh": 10.0,
                "max_charge_kw": 4.0,
                "max_discharge_kw": 4.0,
                "max_pv_kw": 4.0,
                "inverter_efficiency": 0.96,
            },
        },
        "static_loads": {"base": {}},
    }
    pv_forecasts = {}
    if roof_pv_kw is not None:
        raw["pv_arrays"] = {"roof": {"max_power_kw": 1.0}}
        pv_forecasts = {"roof": [roof_pv_kw] * horizon}
    bundle = SolveBundle(
        solve_time_utc=datetime(2026, 6, 1, 12, tzinfo=timezone.utc),
        horizon_prices=[0.25] * horizon,
        horizon_export_prices=[0.10] * horizon,
        horizon_confidence=[1.0] * horizon,
        pv_forecast=[roof_pv_kw or 0.0] * horizon,
        base_load_forecast=[3.0] * horizon,
        pv_forecasts=pv_forecasts,
        hybrid_inverter_inputs={
            "hi": HybridInverterInputs(soc_kwh=5.0, pv_forecast_kw=[hybrid_pv_kw] * (horizon + 2)),
        },
    )
    return build_and_solve(bundle, MimirheimConfig.model_validate(raw)).naive_cost_eur


def test_naive_cost_counts_a_hybrid_inverters_own_panels() -> None:
    """Without storage dispatch a hybrid's panels still feed the house.

    2.0 kW of panels through the 0.96 inverter cover 1.92 kW of the 3.0 kW
    load, leaving 1.08 kW to import each step:
    1.08 kW x 0.25 h x 0.25 EUR/kWh x 4 steps = 0.27 EUR.

    Leaving the panels out would price the whole load, 0.75 EUR, and credit
    the plan with saving what the panels produce on their own.
    """
    assert _hybrid_naive_cost(hybrid_pv_kw=2.0) == pytest.approx(0.27, abs=1e-9)


def test_naive_cost_clips_a_hybrid_inverters_panels_to_max_pv_kw() -> None:
    """A forecast above max_pv_kw delivers only max_pv_kw, after the inverter.

    6.0 kW forecast against a 4.0 kW MPPT: 3.84 kW AC against a 3.0 kW load
    exports 0.84 kW each step at 0.10 EUR/kWh:
    -0.84 kW x 0.25 h x 0.10 EUR/kWh x 4 steps = -0.084 EUR.
    """
    assert _hybrid_naive_cost(hybrid_pv_kw=6.0) == pytest.approx(-0.084, abs=1e-9)


def test_naive_cost_adds_a_hybrid_inverters_panels_to_the_arrays() -> None:
    """Array and hybrid panels add up, each clipped to its own ceiling.

    Roof forecast 1.5 kW on a 1.0 kW array, hybrid 1.0 kW through 0.96:
    3.0 - 1.0 - 0.96 = 1.04 kW import, x 0.25 h x 0.25 EUR/kWh x 4 = 0.26 EUR.
    """
    assert _hybrid_naive_cost(hybrid_pv_kw=1.0, roof_pv_kw=1.5) == pytest.approx(0.26, abs=1e-9)


def test_a_degraded_objective_is_reported_on_the_result() -> None:
    """build_and_solve must copy the builder's flag onto the SolveResult.

    ObjectiveBuilder records the degradation; the result is what gets
    published. A flag that stays on the builder is never seen by anyone.
    """
    from unittest.mock import patch

    from mimirheim.core import model_builder
    from mimirheim.core.objective import ObjectiveBuilder

    class _Degrading(ObjectiveBuilder):
        def build(self, *args, **kwargs):
            budget = super().build(*args, **kwargs)
            self.strategy_degraded = True
            return budget

    horizon = 4
    config = MimirheimConfig.model_validate(
        {
            "mqtt": {"host": "localhost", "client_id": "test"},
            "grid": {"import_limit_kw": 20.0, "export_limit_kw": 20.0},
            "static_loads": {"base": {}},
        }
    )
    bundle = SolveBundle(
        solve_time_utc=datetime(2026, 6, 1, 12, tzinfo=timezone.utc),
        horizon_prices=[0.25] * horizon,
        horizon_export_prices=[0.10] * horizon,
        horizon_confidence=[1.0] * horizon,
        pv_forecast=[0.0] * horizon,
        base_load_forecast=[1.0] * horizon,
    )

    assert build_and_solve(bundle, config).strategy_degraded is False
    with patch.object(model_builder, "ObjectiveBuilder", _Degrading):
        assert build_and_solve(bundle, config).strategy_degraded is True


def _hybrid_solve(*, start_soc_kwh: float, pv_kw: float, load_kw: float) -> SolveResult:
    """Solve four flat-priced steps with one hybrid inverter and a static load."""
    horizon = 4
    config = MimirheimConfig.model_validate(
        {
            "mqtt": {"host": "localhost", "client_id": "test"},
            "grid": {"import_limit_kw": 20.0, "export_limit_kw": 20.0},
            "hybrid_inverters": {
                "hi": {
                    "capacity_kwh": 10.0,
                    "max_charge_kw": 4.0,
                    "max_discharge_kw": 4.0,
                    "max_pv_kw": 4.0,
                    "battery_charge_efficiency": 0.95,
                    "battery_discharge_efficiency": 0.9,
                    "inverter_efficiency": 0.96,
                },
            },
            "static_loads": {"base": {}},
        }
    )
    bundle = SolveBundle(
        solve_time_utc=datetime(2026, 6, 1, 12, tzinfo=timezone.utc),
        horizon_prices=[0.25] * horizon,
        horizon_export_prices=[0.0] * horizon,
        horizon_confidence=[1.0] * horizon,
        pv_forecast=[0.0] * horizon,
        base_load_forecast=[load_kw] * horizon,
        hybrid_inverter_inputs={
            "hi": HybridInverterInputs(soc_kwh=start_soc_kwh, pv_forecast_kw=[pv_kw] * horizon),
        },
    )
    return build_and_solve(bundle, config)


def test_soc_credit_counts_a_hybrid_inverter_charging_from_its_own_panels() -> None:
    """Energy a hybrid inverter stores over the horizon is credited, like a battery's.

    Export pays nothing and there is no load, so the panels' 4 kW can only go
    into the cell: the SOC rises and the credit must be positive. It is valued
    on the way out, cell to AC: avg import price x SOC change x discharge
    efficiency x inverter efficiency.
    """
    result = _hybrid_solve(start_soc_kwh=2.0, pv_kw=4.0, load_kw=0.0)

    end_soc = result.schedule[-1].devices["hi"].soc_kwh
    assert end_soc > 2.0
    assert result.soc_credit_eur > 0.0
    assert result.soc_credit_eur == pytest.approx(0.25 * (end_soc - 2.0) * 0.9 * 0.96)


def test_soc_credit_of_a_hybrid_inverter_follows_the_cell_not_the_ac_side() -> None:
    """Solar passed straight through to the house is not energy stored.

    With the cell full, the panels feed the load through the inverter: the
    hybrid's AC kW is positive at every step while its SOC does not move. A
    credit summed from AC kW, as for a plain battery, would come out strongly
    negative; reading the SOC it must stay at the value of the SOC change.
    """
    result = _hybrid_solve(start_soc_kwh=10.0, pv_kw=2.0, load_kw=1.5)

    assert all(step.devices["hi"].kw > 0.0 for step in result.schedule)
    end_soc = result.schedule[-1].devices["hi"].soc_kwh
    assert result.soc_credit_eur == pytest.approx(0.25 * (end_soc - 10.0) * 0.9 * 0.96)


# ---------------------------------------------------------------------------
# soc_credit_eur is measured at the cell for every storage device
# ---------------------------------------------------------------------------


def _storage_config(section: str) -> MimirheimConfig:
    """A battery, or an EV charger with V2H, that charges at 95%.

    The two discharge efficiencies differ, so that reading the wrong one
    changes the result.
    """
    discharge_efficiency = {"batteries": 0.9, "ev_chargers": 0.85}[section]
    store = {
        "capacity_kwh": 40.0,
        "charge_segments": [{"power_max_kw": 4.0, "efficiency": 0.95}],
        "discharge_segments": [{"power_max_kw": 4.0, "efficiency": discharge_efficiency}],
    }
    return MimirheimConfig.model_validate(
        {
            "mqtt": {"host": "localhost", "client_id": "test"},
            "grid": {"import_limit_kw": 20.0, "export_limit_kw": 20.0},
            section: {"store": store},
        }
    )


# Discharge efficiency per device under test, matching _storage_config.
_STORAGE_CASES = [("batteries", 0.9), ("ev_chargers", 0.85)]


def _storage_bundle() -> SolveBundle:
    """A single step at 0.25 EUR/kWh, with the store at 2 kWh."""
    return SolveBundle(
        solve_time_utc=datetime(2026, 6, 1, 12, tzinfo=timezone.utc),
        horizon_prices=[0.25],
        horizon_export_prices=[0.0],
        horizon_confidence=[1.0],
        pv_forecast=[0.0],
        base_load_forecast=[0.0],
        battery_inputs={"store": BatteryInputs(soc_kwh=2.0)},
        ev_inputs={"store": EvInputs(soc_kwh=2.0, available=True)},
    )


@pytest.mark.parametrize(("section", "discharge_eff"), _STORAGE_CASES)
def test_soc_credit_of_absorbed_energy_is_measured_at_the_cell(
    section: str, discharge_eff: float
) -> None:
    """Charging losses must not be credited as stored energy.

    The device absorbs 4 kW for a quarter hour, so 1.0 kWh crosses its AC
    terminals but only 0.95 kWh reaches the cell. Valuing the AC figure
    credits energy that was lost as heat in the charger and never existed in
    the cell to be discharged later.
    """
    credit = _credit(_storage_bundle(), _storage_config(section), final_soc_kwh=2.95)

    # 0.95 kWh gained at the cell, worth discharge_eff x that at the AC
    # terminals on the way back out, valued at the average import price.
    assert credit == pytest.approx(0.25 * 0.95 * discharge_eff)


@pytest.mark.parametrize(("section", "discharge_eff"), _STORAGE_CASES)
def test_soc_credit_of_delivered_energy_is_measured_at_the_cell(
    section: str, discharge_eff: float
) -> None:
    """Energy spent from the cell is debited in full, not net of discharge loss.

    The device delivers 3.6 kW for a quarter hour, which is 0.9 kWh of AC. The
    cell gave up 1.0 kWh to produce it. Charging the AC figure understates the
    loss, so the horizon looks cheaper than it was.
    """
    credit = _credit(_storage_bundle(), _storage_config(section), final_soc_kwh=1.0)

    # 1.0 kWh drained from the cell, worth discharge_eff kWh of AC.
    assert credit == pytest.approx(-0.25 * 1.0 * discharge_eff)


def test_soc_credit_skips_an_unavailable_ev() -> None:
    """An unplugged EV's soc[t] is a free variable, not its real SOC.

    The availability gate forces the power variables to zero and returns
    without adding a SOC balance constraint, so the schedule reports the
    variable's lower bound. Valuing that against the real initial SOC would
    debit the whole pack as though it had been emptied. Under the superseded
    AC-side formula the guard was redundant, because the AC power was pinned
    to zero; it is now the only thing preventing a large wrong figure.
    """
    bundle = _storage_bundle().model_copy(
        update={"ev_inputs": {"store": EvInputs(soc_kwh=20.0, available=False)}}
    )

    assert _credit(bundle, _storage_config("ev_chargers"), final_soc_kwh=0.0) == 0.0


def test_soc_credit_skips_a_charge_only_ev() -> None:
    """Energy charged into a car without V2H is consumption, not storage.

    It can never be discharged to displace grid import, so it has no future
    value to the household. Before the guard, an empty discharge segment list
    fell back to an efficiency of 1.0 and credited the car above a battery.
    """
    config = MimirheimConfig.model_validate(
        {
            "mqtt": {"host": "localhost", "client_id": "test"},
            "grid": {"import_limit_kw": 20.0, "export_limit_kw": 20.0},
            "ev_chargers": {
                "store": {
                    "capacity_kwh": 40.0,
                    "charge_segments": [{"power_max_kw": 4.0, "efficiency": 0.95}],
                }
            },
        }
    )
    assert _credit(_storage_bundle(), config, final_soc_kwh=2.95) == 0.0


def test_charge_only_ev_is_charged_to_its_target_and_not_credited() -> None:
    """End to end: the reproduction from issue #209.

    Two hours at 0.30 EUR/kWh, then two at 0.10, with a charge-only car that
    needs 10 kWh before the end of the horizon. The car must be charged with
    exactly the energy it needs, in the cheap hours, and contribute nothing to
    soc_credit_eur. Valuing the terminal SOC drove the solver to charge 22 kWh,
    and the credit then reported the extra energy as a saving.
    """
    t0 = datetime(2026, 11, 1, 18, tzinfo=timezone.utc)
    horizon = 16
    config = MimirheimConfig.model_validate(
        {
            "mqtt": {"host": "localhost", "client_id": "test"},
            "grid": {"import_limit_kw": 17.0, "export_limit_kw": 17.0},
            "static_loads": {"base": {}},
            "ev_chargers": {
                "car": {
                    "capacity_kwh": 60.0,
                    "min_soc_kwh": 5.0,
                    "charge_segments": [{"power_max_kw": 11.0, "efficiency": 1.0}],
                }
            },
        }
    )
    bundle = SolveBundle(
        solve_time_utc=t0,
        horizon_prices=[0.30] * 8 + [0.10] * 8,
        horizon_export_prices=[0.05] * horizon,
        horizon_confidence=[1.0] * horizon,
        pv_forecast=[0.0] * horizon,
        base_load_forecast=[0.5] * horizon,
        ev_inputs={
            "car": EvInputs(
                soc_kwh=20.0,
                available=True,
                target_soc_kwh=30.0,
                window_latest=t0 + timedelta(hours=4),
            )
        },
    )

    result = build_and_solve(bundle, config)

    assert result.schedule[-1].devices["car"].soc_kwh == pytest.approx(30.0, abs=1e-4)
    # All 10 kWh in the cheap hours: 0.5 kW base load at 0.30 for two hours,
    # then 0.5 kW base load plus 10 kWh of charging at 0.10.
    assert result.optimised_cost_eur == pytest.approx(0.30 + 0.10 + 1.00, abs=1e-4)
    assert result.soc_credit_eur == 0.0


def _charge_only_ev_config(
    efficiency: float = 1.0, derate: tuple[float, float] | None = None
) -> MimirheimConfig:
    """A charge-only EV charger with one 11 kW segment, and a static base load.

    ``derate`` is ``(reduce_charge_above_soc_kwh, reduce_charge_min_kw)``.
    """
    car: dict[str, object] = {
        "capacity_kwh": 60.0,
        "min_soc_kwh": 5.0,
        "charge_segments": [{"power_max_kw": 11.0, "efficiency": efficiency}],
    }
    if derate is not None:
        car["reduce_charge_above_soc_kwh"], car["reduce_charge_min_kw"] = derate
    return MimirheimConfig.model_validate(
        {
            "mqtt": {"host": "localhost", "client_id": "test"},
            "grid": {"import_limit_kw": 17.0, "export_limit_kw": 17.0},
            "static_loads": {"base": {}},
            "ev_chargers": {"car": car},
        }
    )


def _ev_bundle(horizon: int, *, available: bool = True) -> SolveBundle:
    return SolveBundle(
        solve_time_utc=datetime(2026, 11, 1, 18, tzinfo=timezone.utc),
        horizon_prices=[0.30] * horizon,
        horizon_export_prices=[0.05] * horizon,
        horizon_confidence=[1.0] * horizon,
        pv_forecast=[0.0] * horizon,
        base_load_forecast=[0.5] * horizon,
        ev_inputs={"car": EvInputs(soc_kwh=20.0, available=available)},
    )


def test_naive_ev_charges_at_full_power_from_the_first_step() -> None:
    """The naive car takes the plan's cell energy as fast as the charger allows.

    The plan ends 10 kWh fuller. At 11 kW and 100% efficiency a quarter hour
    adds 2.75 kWh, so three full steps add 8.25 kWh and the fourth delivers
    the remaining 1.75 kWh at 7 kW. Nothing is drawn after that, whenever the
    plan itself charged.
    """
    load = _naive_load_kw(_ev_bundle(6), _charge_only_ev_config(), "car", final_soc_kwh=30.0)

    assert load == pytest.approx([11.0, 11.0, 11.0, 7.0, 0.0, 0.0])


def test_naive_ev_follows_the_charge_taper() -> None:
    """A derated car charges at the ceiling for each step's start-of-step SOC.

    Derating starts at 20 kWh and falls to 1 kW at 60 kWh, so the ceiling is
    ``16 - 0.25 * soc`` kW. From 20 kWh: 11 kW adds 2.75 kWh (22.75), then
    10.3125 kW adds 2.578125 (25.328125), then 9.66796875 kW adds 2.4169921875
    (27.7451171875). The last 2.2548828125 kWh to reach 30 kWh fit under that
    step's 9.063720703125 kW ceiling, at 9.01953125 kW.
    """
    load = _naive_load_kw(
        _ev_bundle(6), _charge_only_ev_config(derate=(20.0, 1.0)), "car", final_soc_kwh=30.0
    )

    assert load == pytest.approx([11.0, 10.3125, 9.66796875, 9.01953125, 0.0, 0.0])


def test_naive_ev_taper_applies_to_cell_energy_after_losses() -> None:
    """Start-of-step SOC is cell energy, so losses slow the taper too.

    At 90% the first full 11 kW step adds 2.475 kWh (22.475 kWh). The second
    step's ceiling is ``16 - 0.25 * 22.475 = 10.38125`` kW, adding 2.33578125
    kWh (24.81078125). The last 1.18921875 kWh to reach 26 kWh need
    ``1.18921875 / (0.9 * 0.25)`` kW, under that step's 9.7973046875 kW ceiling.
    """
    load = _naive_load_kw(
        _ev_bundle(4), _charge_only_ev_config(efficiency=0.9, derate=(20.0, 1.0)), "car", final_soc_kwh=26.0
    )

    assert load == pytest.approx([11.0, 10.38125, 1.18921875 / 0.225, 0.0])


def test_naive_ev_draws_charging_losses_from_the_grid() -> None:
    """The naive car needs the same cell energy, so losses add to its draw.

    At 90% a full 11 kW step adds 2.475 kWh to the cell. 4.95 kWh of cell
    energy takes exactly two full steps.
    """
    load = _naive_load_kw(
        _ev_bundle(3), _charge_only_ev_config(efficiency=0.9), "car", final_soc_kwh=24.95
    )

    assert load == pytest.approx([11.0, 11.0, 0.0])


def test_naive_ev_is_idle_when_unplugged_or_not_charged() -> None:
    """No energy delivered in the plan means no energy in the baseline."""
    unplugged = _naive_load_kw(
        _ev_bundle(2, available=False), _charge_only_ev_config(), "car", final_soc_kwh=5.0
    )
    idle = _naive_load_kw(_ev_bundle(2), _charge_only_ev_config(), "car", final_soc_kwh=20.0)

    assert unplugged == [0.0, 0.0]
    assert idle == [0.0, 0.0]


@pytest.mark.parametrize(("opens_minutes", "first"), [(-30, 0), (0, 0), (20, 2), (30, 2)])
def test_naive_ev_waits_for_the_start_of_its_window(opens_minutes: int, first: int) -> None:
    """The plan may not charge before window_earliest, so neither does the baseline.

    A window that opens within a step allows charging from the next step on.
    """
    bundle = _ev_bundle(6)
    opens = bundle.solve_time_utc + timedelta(minutes=opens_minutes)
    car = bundle.ev_inputs["car"].model_copy(update={"window_earliest": opens})
    bundle = bundle.model_copy(update={"ev_inputs": {"car": car}})

    load = _naive_load_kw(bundle, _charge_only_ev_config(), "car", final_soc_kwh=25.5)

    assert load == pytest.approx([0.0] * first + [11.0, 11.0] + [0.0] * (4 - first))


def test_a_car_with_a_later_window_shows_no_loss() -> None:
    """1 kWh for the car, prices 0.10, 0.10, 0.30, 0.30, charging from the third step.

    No plan can charge earlier, so the baseline costs 0.50 as well. It was
    0.30, a loss of 0.20 that no plan could avoid.
    """
    config = MimirheimConfig.model_validate(
        {
            "mqtt": {"host": "localhost", "client_id": "test"},
            "grid": {"import_limit_kw": 17.0, "export_limit_kw": 17.0},
            "static_loads": {"base": {}},
            "ev_chargers": {
                "car": {
                    "capacity_kwh": 50.0,
                    "charge_segments": [{"power_max_kw": 4.0, "efficiency": 1.0}],
                }
            },
        }
    )
    t0 = datetime(2026, 11, 1, 18, tzinfo=timezone.utc)
    bundle = _bundle(
        import_prices=[0.10, 0.10, 0.30, 0.30],
        export_prices=[0.0] * 4,
        pv_forecast=[0.0] * 4,
        base_load_forecast=[1.0] * 4,
    ).model_copy(
        update={
            "solve_time_utc": t0,
            "ev_inputs": {
                "car": EvInputs(
                    soc_kwh=5.0,
                    available=True,
                    target_soc_kwh=6.0,
                    window_earliest=t0 + timedelta(minutes=30),
                    window_latest=t0 + timedelta(hours=1),
                )
            },
        }
    )

    result = build_and_solve(bundle, config)

    assert result.optimised_cost_eur == pytest.approx(0.50, abs=1e-6)
    assert result.naive_cost_eur == pytest.approx(0.50, abs=1e-6)


# --- Heat in the baseline ------------------------------------------------------

_STAGES = [
    {"elec_kw": 0.0, "cop": 0.0},
    {"elec_kw": 1.0, "cop": 4.0},
    {"elec_kw": 3.0, "cop": 3.0},
]


@pytest.mark.parametrize(
    ("section", "field", "settings", "inputs", "naive_kw"),
    [
        # The tank must be heated once to stay above 42 C. A second step at 0.20
        # is worth it too, because heat that is left counts at the average of 0.25.
        pytest.param(
            "thermal_boilers",
            "thermal_boiler_inputs",
            {
                "volume_liters": 172.0,
                "elec_power_kw": 2.0,
                "setpoint_c": 60.0,
                "min_temp_c": 42.0,
                "cooling_rate_k_per_hour": 4.0,
                "min_run_steps": 1,
            },
            {"current_temp_c": 45.0},
            [2.0, 2.0, 0.0, 0.0],
            id="boiler",
        ),
        # 3 kWh of heat is two steps of 1.5 kWh.
        pytest.param(
            "space_heating_hps",
            "space_heating_inputs",
            {"elec_power_kw": 2.0, "cop": 3.0, "min_run_steps": 1},
            {"heat_needed_kwh": 3.0},
            [2.0, 2.0, 0.0, 0.0],
            id="heat pump",
        ),
        # The plan runs stage 1 at 0.20 and stage 2 at 0.10, which gives 1 and
        # 2.25 kWh of heat. The baseline starts at the top stage of 3 kW. Adding
        # up the stages would give 4 kW, which the heat pump cannot draw.
        pytest.param(
            "space_heating_hps",
            "space_heating_inputs",
            {"stages": _STAGES, "min_run_steps": 1},
            {"heat_needed_kwh": 3.25},
            [3.0, 1.0, 0.0, 0.0],
            id="heat pump with stages",
        ),
        # Water and house share one compressor: a step for each, not both at once.
        pytest.param(
            "combi_heat_pumps",
            "combi_hp_inputs",
            {
                "elec_power_kw": 2.0,
                "cop_dhw": 2.5,
                "cop_sh": 4.0,
                "volume_liters": 172.0,
                "setpoint_c": 65.0,
                "min_temp_c": 42.0,
                "cooling_rate_k_per_hour": 4.0,
                "min_run_steps": 1,
            },
            {"current_temp_c": 45.0, "heat_needed_kwh": 2.0},
            [2.0, 2.0, 0.0, 0.0],
            id="combined heat pump",
        ),
    ],
)
def test_the_baseline_heats_with_the_electricity_of_the_plan_from_the_first_step(
    section: str, field: str, settings: dict, inputs: dict, naive_kw: list[float]
) -> None:
    """Every step is cheaper than the one before, so the plan heats late.

    The steps cost 0.40, 0.30, 0.20 and 0.10 EUR/kWh.
    """
    config = MimirheimConfig.model_validate(
        {
            "mqtt": {"host": "localhost", "client_id": "test"},
            "grid": {"import_limit_kw": 17.0, "export_limit_kw": 17.0},
            "static_loads": {"base": {}},
            section: {"device": settings},
        }
    )
    prices = [0.40, 0.30, 0.20, 0.10]
    bundle = SolveBundle.model_validate(
        {
            "solve_time_utc": datetime(2026, 11, 1, 18, tzinfo=timezone.utc),
            "horizon_prices": prices,
            "horizon_export_prices": [0.0] * 4,
            "horizon_confidence": [1.0] * 4,
            "pv_forecast": [0.0] * 4,
            "base_load_forecast": [1.0] * 4,
            field: {"device": inputs},
        }
    )

    result = build_and_solve(bundle, config)

    planned = [-step.devices["device"].kw for step in result.schedule]
    assert sum(planned) == pytest.approx(sum(naive_kw), abs=1e-6)
    expected = sum((1.0 + kw) * price * 0.25 for kw, price in zip(naive_kw, prices, strict=True))
    assert result.naive_cost_eur == pytest.approx(expected, abs=1e-6)


@pytest.mark.parametrize("heat_pump", [False, True])
def test_a_heat_pump_does_not_hide_what_a_battery_saves(heat_pump: bool) -> None:
    """A 1 kW battery at 0.95 saves 0.025 EUR in cash, and still does beside a heat pump.

    The heat pump needs 1 kWh, which both sides buy at 0.20. When only the
    plan paid for it, the saving was -0.175.
    """
    segments = [{"power_max_kw": 1.0, "efficiency": 0.95}]
    sections: dict[str, Any] = {
        "batteries": {
            "bat": {
                "capacity_kwh": 10.0,
                "charge_segments": segments,
                "discharge_segments": segments,
            }
        }
    }
    inputs: dict[str, Any] = {"battery_inputs": {"bat": {"soc_kwh": 5.0}}}
    if heat_pump:
        sections["space_heating_hps"] = {
            "hp": {"elec_power_kw": 4.0, "cop": 3.0, "min_run_steps": 1}
        }
        inputs["space_heating_inputs"] = {"hp": {"heat_needed_kwh": 3.0}}
    result = build_and_solve(
        bundle(4, prices=[0.20, 0.20, 0.25, 0.25], load=4.0, **inputs),
        household(static_loads={"house": {}}, **sections),
    )
    saving = result.naive_cost_eur - result.optimised_cost_eur
    assert saving == pytest.approx(0.025, abs=1e-6)


def test_naive_baseline_leaves_a_v2h_ev_to_the_soc_credit() -> None:
    """A V2H car is storage: its energy is valued by soc_credit_eur instead."""
    config = _storage_config("ev_chargers")
    assert _naive_load_kw(_storage_bundle(), config, "store", final_soc_kwh=2.95) == [0.0]


def test_naive_cost_includes_the_flexible_load() -> None:
    """The flexible load adds to base load before the import/export split."""
    bundle = _ev_bundle(2).model_copy(update={"pv_forecast": [12.0, 0.0]})
    # 5.5 kWh is two full steps of 11 kW.
    ctx = _context(2, final_soc_kwh=25.5)
    cost = _compute_naive_cost(bundle, ctx, _devices(bundle, _charge_only_ev_config(), ctx))

    # Step 0: 0.5 + 11.0 - 12.0 = -0.5 kW exported. Step 1: 11.5 kW imported.
    assert cost == pytest.approx(-0.5 * 0.05 * 0.25 + 11.5 * 0.30 * 0.25)


def test_smart_charging_of_a_charge_only_ev_shows_as_a_saving() -> None:
    """End to end: the #209 reproduction, with the car in the baseline.

    Two hours at 0.30 EUR/kWh, then two at 0.10, and a car that needs 10 kWh.
    The naive car charges the 10 kWh at once, at 0.30; the plan waits for 0.10.
    The difference, 10 kWh x 0.20 EUR/kWh, is what smart charging saves.
    """
    t0 = datetime(2026, 11, 1, 18, tzinfo=timezone.utc)
    horizon = 16
    bundle = SolveBundle(
        solve_time_utc=t0,
        horizon_prices=[0.30] * 8 + [0.10] * 8,
        horizon_export_prices=[0.05] * horizon,
        horizon_confidence=[1.0] * horizon,
        pv_forecast=[0.0] * horizon,
        base_load_forecast=[0.5] * horizon,
        ev_inputs={
            "car": EvInputs(
                soc_kwh=20.0,
                available=True,
                target_soc_kwh=30.0,
                window_latest=t0 + timedelta(hours=4),
            )
        },
    )

    result = build_and_solve(bundle, _charge_only_ev_config())

    # Base load 0.40 plus the car's 10 kWh at 0.30.
    assert result.naive_cost_eur == pytest.approx(0.40 + 3.00, abs=1e-4)
    saving = result.naive_cost_eur - (result.optimised_cost_eur - result.soc_credit_eur)
    assert saving == pytest.approx(2.00, abs=1e-4)


def _dishwasher_config() -> MimirheimConfig:
    """A deferrable load drawing 2 kW then 1 kW, and a static base load."""
    return MimirheimConfig.model_validate(
        {
            "mqtt": {"host": "localhost", "client_id": "test"},
            "grid": {"import_limit_kw": 17.0, "export_limit_kw": 17.0},
            "static_loads": {"base": {}},
            "deferrable_loads": {"dishwasher": {"power_profile": [2.0, 1.0]}},
        }
    )


def test_naive_deferrable_load_starts_at_the_start_of_its_window() -> None:
    """A load the solver scheduled runs its profile from the window's first
    step in the baseline, wherever the plan put it."""
    t0 = datetime(2026, 11, 1, 18, tzinfo=timezone.utc)
    bundle = _ev_bundle(7).model_copy(
        update={
            "ev_inputs": {},
            "deferrable_windows": {
                "dishwasher": DeferrableWindow(
                    earliest=t0 + timedelta(minutes=30), latest=t0 + timedelta(minutes=105)
                )
            },
        }
    )

    load = _naive_load_kw(bundle, _dishwasher_config(), "dishwasher")

    assert load == pytest.approx([0.0, 0.0, 2.0, 1.0, 0.0, 0.0, 0.0])


def test_naive_deferrable_load_already_running_draws_as_planned() -> None:
    """A running or committed load was not scheduled by this solve: the
    baseline draws exactly what the plan draws, so it nets out."""
    bundle = _ev_bundle(3)
    started = bundle.solve_time_utc - timedelta(minutes=15)
    bundle = bundle.model_copy(
        update={"ev_inputs": {}, "deferrable_start_times": {"dishwasher": started}}
    )
    load = _naive_load_kw(bundle, _dishwasher_config(), "dishwasher")

    assert load == pytest.approx([1.0, 0.0, 0.0])


def test_smart_timing_of_a_deferrable_load_shows_as_a_saving() -> None:
    """End to end: the deferrable case from #209.

    10 kWh in a window that opens at 0.30 EUR/kWh and ends at 0.10. The naive
    dishwasher runs at the start of the window, the plan in the cheap hours.
    """
    t0 = datetime(2026, 11, 1, 18, tzinfo=timezone.utc)
    horizon = 16
    config = MimirheimConfig.model_validate(
        {
            "mqtt": {"host": "localhost", "client_id": "test"},
            "grid": {"import_limit_kw": 17.0, "export_limit_kw": 17.0},
            "static_loads": {"base": {}},
            "deferrable_loads": {"dishwasher": {"power_profile": [5.0] * 8}},
        }
    )
    bundle = SolveBundle(
        solve_time_utc=t0,
        horizon_prices=[0.30] * 8 + [0.10] * 8,
        horizon_export_prices=[0.05] * horizon,
        horizon_confidence=[1.0] * horizon,
        pv_forecast=[0.0] * horizon,
        base_load_forecast=[0.5] * horizon,
        deferrable_windows={
            "dishwasher": DeferrableWindow(earliest=t0, latest=t0 + timedelta(hours=4))
        },
    )

    result = build_and_solve(bundle, config)

    assert result.naive_cost_eur == pytest.approx(0.40 + 3.00, abs=1e-4)
    saving = result.naive_cost_eur - (result.optimised_cost_eur - result.soc_credit_eur)
    assert saving == pytest.approx(2.00, abs=1e-4)


def test_soc_credit_of_a_battery_follows_the_solver_soc() -> None:
    """End to end: the credit is derived from the SOC the solver reported.

    Prices fall across the horizon and nothing consumes power, so the battery
    charges in the cheap steps and ends fuller than it started. Asserting
    through build_and_solve proves soc_kwh is populated on the real path, not
    only in hand-built schedules.
    """
    horizon = 4
    config = MimirheimConfig.model_validate(
        {
            "mqtt": {"host": "localhost", "client_id": "test"},
            "grid": {"import_limit_kw": 20.0, "export_limit_kw": 20.0},
            "batteries": {
                "bat": {
                    "capacity_kwh": 10.0,
                    "charge_segments": [{"power_max_kw": 4.0, "efficiency": 0.95}],
                    "discharge_segments": [{"power_max_kw": 4.0, "efficiency": 0.9}],
                }
            },
        }
    )
    bundle = SolveBundle(
        solve_time_utc=datetime(2026, 6, 1, 12, tzinfo=timezone.utc),
        horizon_prices=[0.05, 0.05, 0.40, 0.40],
        horizon_export_prices=[0.0] * horizon,
        horizon_confidence=[1.0] * horizon,
        pv_forecast=[0.0] * horizon,
        base_load_forecast=[2.0] * horizon,
        battery_inputs={"bat": BatteryInputs(soc_kwh=2.0)},
    )

    result = build_and_solve(bundle, config)

    end_soc = result.schedule[-1].devices["bat"].soc_kwh
    assert end_soc is not None
    # Without this the solver leaving the battery alone would make both sides
    # of the assertion below zero, passing green while proving nothing.
    assert end_soc > 2.0
    avg_price = sum(bundle.horizon_prices) / horizon
    assert result.soc_credit_eur == pytest.approx(avg_price * (end_soc - 2.0) * 0.9)


# --- The value of stored energy in the objective -------------------------------


def test_panel_power_is_used_at_once_when_storing_it_only_loses() -> None:
    """The example of ticket 07: the house needs 4 kW, the panels give 2 kW DC.

    At a constant price of 0.30 EUR/kWh, 1 kWh of panel power gives the house
    0.9 kWh now, or 0.95 x 0.95 x 0.9 = 0.81 kWh by way of the battery.
    """
    result = build_and_solve(
        bundle(
            4,
            prices=0.30,
            load=4.0,
            hybrid_inverter_inputs={"hybrid": {"soc_kwh": 5.0, "pv_forecast_kw": [2.0] * 4}},
        ),
        household(
            static_loads={"house": {}},
            hybrid_inverters={
                "hybrid": {
                    "capacity_kwh": 10.0,
                    "max_charge_kw": 4.0,
                    "max_discharge_kw": 4.0,
                    "battery_charge_efficiency": 0.95,
                    "battery_discharge_efficiency": 0.95,
                    "inverter_efficiency": 0.9,
                    "max_pv_kw": 2.0,
                }
            },
        ),
    )
    assert min(step.devices["hybrid"].kw for step in result.schedule) >= 1.8 - 1e-6
    # The house uses 4 kWh, of which the panels give 1.8.
    net_cost = result.optimised_cost_eur - result.soc_credit_eur
    assert net_cost == pytest.approx(0.66, abs=1e-6)


_LOSSY = [{"power_max_kw": 4.0, "efficiency": 0.8}]


@pytest.mark.parametrize(
    ("section", "field", "settings", "inputs"),
    [
        (
            "batteries",
            "battery_inputs",
            {"capacity_kwh": 10.0, "charge_segments": _LOSSY, "discharge_segments": _LOSSY},
            {"soc_kwh": 5.0},
        ),
        (
            "ev_chargers",
            "ev_inputs",
            {"capacity_kwh": 10.0, "charge_segments": _LOSSY, "discharge_segments": _LOSSY},
            {"soc_kwh": 5.0, "available": True},
        ),
        (
            "hybrid_inverters",
            "hybrid_inverter_inputs",
            {
                "capacity_kwh": 10.0,
                "max_charge_kw": 4.0,
                "max_discharge_kw": 4.0,
                "battery_charge_efficiency": 1.0,
                "battery_discharge_efficiency": 0.8,
                "inverter_efficiency": 1.0,
                "max_pv_kw": 1.0,
            },
            {"soc_kwh": 5.0, "pv_forecast_kw": [0.0] * 4},
        ),
    ],
)
def test_the_objective_values_stored_energy_as_the_credit_does(
    section: str, field: str, settings: dict, inputs: dict
) -> None:
    """The objective is 4 times the costs in EUR, minus the value of what is stored.

    The start charge of 5 kWh is a constant that the credit takes off.
    """
    prices = [0.20, 0.50, 0.30, 0.20]
    result = build_and_solve(
        bundle(4, prices=prices, load=2.0, **{field: {"device": inputs}}),
        household(static_loads={"house": {}}, **{section: {"device": settings}}),
    )
    assert result.soc_credit_eur != 0.0
    start_eur = 5.0 * 0.8 * 0.30
    net_cost = result.optimised_cost_eur - result.soc_credit_eur
    assert result.objective_value == pytest.approx(4 * (net_cost - start_eur), abs=1e-6)


_FULL_POWER = [{"power_max_kw": 4.0, "efficiency": 1.0}]
_CAR = {"ev_chargers": {"car": {"capacity_kwh": 50.0, "charge_segments": _FULL_POWER}}}
_CAR_NEEDS_1_KWH = {
    "ev_inputs": {
        "car": {
            "soc_kwh": 10.0,
            "available": True,
            "target_soc_kwh": 11.0,
            "window_latest": T0 + timedelta(hours=1),
        }
    }
}
_HEAT_PUMP = {"space_heating_hps": {"pump": {"elec_power_kw": 4.0, "cop": 3.0, "min_run_steps": 1}}}
_PUMP_NEEDS_1_KWH = {"space_heating_inputs": {"pump": {"heat_needed_kwh": 3.0}}}
_APPLIANCE = {
    "deferrable_loads": {
        "washer": {
            "power_profile": [4.0],
            "topic_window_earliest": "washer/earliest",
            "topic_window_latest": "washer/latest",
        }
    }
}
_WASHER_RUNS_WITHIN_THE_HOUR = {
    "deferrable_windows": {"washer": {"earliest": T0, "latest": T0 + timedelta(hours=1)}}
}


@pytest.mark.parametrize("strategy", ["minimize_cost", "balanced", "minimize_consumption"])
@pytest.mark.parametrize(
    ("section", "inputs"),
    [
        pytest.param(_CAR, _CAR_NEEDS_1_KWH, id="car"),
        pytest.param(_HEAT_PUMP, _PUMP_NEEDS_1_KWH, id="heat pump"),
        pytest.param(_APPLIANCE, _WASHER_RUNS_WITHIN_THE_HOUR, id="appliance"),
    ],
)
def test_work_does_not_move_to_a_dearer_step_because_its_price_is_uncertain(
    section: dict, inputs: dict, strategy: str
) -> None:
    """The device needs 1 kWh, one step at 4 kW. The second step is the cheapest, at 0.25 EUR/kWh.

    Weighted by its confidence, 0.30 in the last two steps would count as 0.15.
    """
    result = build_and_solve(
        bundle(
            4,
            strategy=strategy,
            prices=[0.26, 0.25, 0.30, 0.30],
            horizon_confidence=[1.0, 1.0, 0.5, 0.5],
            **inputs,
        ),
        household(**section),
    )
    [name] = result.schedule[0].devices
    assert [step.devices[name].kw for step in result.schedule] == pytest.approx(
        [0.0, -4.0, 0.0, 0.0]
    )


@pytest.mark.parametrize("strategy", ["minimize_cost", "balanced", "minimize_consumption"])
def test_the_plan_does_not_depend_on_the_confidence(strategy: str) -> None:
    """Prices count as published, for storage and for work, also with a confidence of 0."""
    battery = {
        "capacity_kwh": 2.0,
        "charge_segments": [{"power_max_kw": 4.0, "efficiency": 0.95}],
        "discharge_segments": [{"power_max_kw": 4.0, "efficiency": 0.95}],
    }
    config = household(static_loads={"house": {}}, batteries={"bat": battery}, **_CAR, **_HEAT_PUMP)

    def result(confidence: list[float]) -> dict:
        inputs = bundle(
            4,
            strategy=strategy,
            prices=[0.40, 0.20, 0.30, 0.60],
            export_prices=[0.35, 0.10, 0.10, 0.50],
            load=1.0,
            static_load_forecasts={"house": [1.0] * 4},
            horizon_confidence=confidence,
            battery_inputs={"bat": {"soc_kwh": 1.0}},
            **_CAR_NEEDS_1_KWH,
            **_PUMP_NEEDS_1_KWH,
        )
        return build_and_solve(inputs, config).model_dump()

    certain = result([1.0] * 4)
    assert certain["schedule"]
    assert result([0.9, 0.1, 0.6, 0.0]) == certain
    assert result([0.0] * 4) == certain


def test_a_cap_is_added_to_the_model_once(monkeypatch: pytest.MonkeyPatch) -> None:
    """Two caps over four steps are eight rows. A second copy only makes the model larger."""
    rows: list[int] = []
    solve = HighsSolverBackend.solve

    def recording(self: HighsSolverBackend, time_limit_seconds: float = 59.0) -> str:
        rows.append(self.model_stats()[1])
        return solve(self, time_limit_seconds)

    monkeypatch.setattr(HighsSolverBackend, "solve", recording)
    inputs = bundle(4, load=1.0, static_load_forecasts={"base": [1.0] * 4})
    caps = {"max_import_kw": 5.0, "max_export_kw": 5.0}
    build_and_solve(inputs, household(static_loads={"base": {}}))
    build_and_solve(inputs, household(static_loads={"base": {}}, constraints=caps))
    assert rows[1] - rows[0] == 8
