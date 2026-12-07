"""Tests for the stored grid energy tax credit in the objective.

The scenario: a battery holds 2 kWh of grid-origin energy (SOC 2 kWh, no
losses, no load). Import costs 0.20 EUR/kWh at every step, so the terminal SOC
value is 0.20 EUR/kWh. Exporting pays the export price plus, when the feature
is on, the refund rate on every credited kWh. The battery exports only when
export price plus credit, weighted like the export revenue, beats the terminal
value.
"""

from datetime import UTC, datetime

import pytest

from mimirheim.config.schema import MimirheimConfig
from mimirheim.core import model_builder
from mimirheim.core.bundle import BatteryInputs, SolveBundle
from mimirheim.core.context import ModelContext
from mimirheim.core.objective import ObjectiveBuilder
from mimirheim.core.solver_backend import CBCSolverBackend
from mimirheim.devices.battery import Battery
from mimirheim.devices.grid import Grid

_IMPORT_PRICE = 0.20


def _config(rate: float, cost_weight: float = 1.0, self_weight: float = 1.0) -> MimirheimConfig:
    grid: dict = {"import_limit_kw": 20.0, "export_limit_kw": 20.0}
    battery: dict = {
        "capacity_kwh": 10.0,
        "charge_segments": [{"power_max_kw": 4.0, "efficiency": 1.0}],
        "discharge_segments": [{"power_max_kw": 4.0, "efficiency": 1.0}],
    }
    if rate > 0.0:
        grid["stored_energy_tax_refund_eur_per_kwh"] = rate
        battery["stored_energy_tax_refund"] = True
    return MimirheimConfig.model_validate(
        {
            "mqtt": {"host": "localhost"},
            "grid": grid,
            "batteries": {"bat": battery},
            "objectives": {
                "balanced_weights": {
                    "cost_weight": cost_weight,
                    "self_sufficiency_weight": self_weight,
                }
            },
        }
    )


def _bundle(strategy: str, export_price: float, confidence: float) -> SolveBundle:
    n = 96
    return SolveBundle(
        strategy=strategy,
        solve_time_utc=datetime(2027, 1, 5, 12, tzinfo=UTC),
        horizon_prices=[_IMPORT_PRICE] * n,
        horizon_export_prices=[export_price] * n,
        horizon_confidence=[confidence] * n,
        pv_forecast=[0.0] * n,
        base_load_forecast=[0.0] * n,
    )


def _solve(
    config: MimirheimConfig, strategy: str, export_price: float, confidence: float = 1.0
) -> tuple[ModelContext, Grid, Battery]:
    ctx = ModelContext(solver=CBCSolverBackend(), horizon=4, dt=0.25)
    grid = Grid(config=config.grid)
    bat = Battery(name="bat", config=config.batteries["bat"])
    grid.add_variables(ctx)
    grid.add_constraints(ctx, inputs=None)
    bat.add_variables(ctx)
    bat.add_constraints(ctx, inputs=BatteryInputs(soc_kwh=2.0), grid_origin_pool_kwh=2.0)
    for t in ctx.T:
        ctx.solver.add_constraint(grid.net_power(t) + bat.net_power(t) == 0)
    if bat.grid_out:
        model_builder._add_grid_origin_coupling(ctx, grid, [bat])
    budget = ObjectiveBuilder().build(
        ctx, [bat], grid, _bundle(strategy, export_price, confidence), config
    )
    assert ctx.solver.solve(time_limit_seconds=budget) in ("optimal", "feasible")
    return ctx, grid, bat


def _exported_kwh(ctx: ModelContext, grid: Grid) -> float:
    return sum(ctx.solver.var_value(grid.export_[t]) for t in ctx.T) * ctx.dt


def _imported_kwh(ctx: ModelContext, grid: Grid) -> float:
    return sum(ctx.solver.var_value(grid.import_[t]) for t in ctx.T) * ctx.dt


@pytest.mark.parametrize("strategy", ["minimize_cost", "minimize_consumption"])
def test_credit_makes_pool_export_worthwhile(strategy: str) -> None:
    # 0.15 alone is below the 0.20 terminal value; 0.15 + 0.10 is above it.
    ctx, grid, _ = _solve(_config(rate=0.0), strategy, export_price=0.15)
    assert _exported_kwh(ctx, grid) == pytest.approx(0.0, abs=1e-6)

    ctx, grid, bat = _solve(_config(rate=0.10), strategy, export_price=0.15)
    assert _exported_kwh(ctx, grid) >= 2.0 - 1e-6
    # The whole starting pool is credited. minimize_cost may also round-trip
    # extra grid energy (see the next test), so the credit can exceed 2 kWh.
    credited = sum(ctx.solver.var_value(bat.grid_out[t]) for t in ctx.T) * ctx.dt
    assert credited >= 2.0 - 1e-6


def test_minimize_consumption_phase_one_lock_unchanged() -> None:
    # Phase 1 minimises import volume without the credit; nothing needs import,
    # so the lock forbids grid charging even though the credit would pay for it.
    ctx, grid, _ = _solve(_config(rate=0.10), "minimize_consumption", export_price=0.15)
    # The lock allows 1e-4 kW of summed import slack, i.e. 1e-4 x 0.25 h here.
    assert _imported_kwh(ctx, grid) <= 1e-4 * ctx.dt + 1e-6


def test_minimize_cost_credit_drives_grid_round_trip() -> None:
    # Import 0.20, export 0.15 + credit 0.10 = 0.25: charging from the grid to
    # export later pays, so the battery exports more than its 2 kWh starting
    # pool and the extra export is credited.
    ctx, grid, bat = _solve(_config(rate=0.10), "minimize_cost", export_price=0.15)
    assert _imported_kwh(ctx, grid) > 1e-3
    assert _exported_kwh(ctx, grid) > 2.0 + 1e-3
    credited = sum(ctx.solver.var_value(bat.grid_out[t]) for t in ctx.T) * ctx.dt
    assert credited > 2.0 + 1e-3


def test_credit_is_confidence_weighted() -> None:
    # Export 0.10 + credit 0.25 = 0.35 beats 0.20 at full confidence. At
    # confidence 0.5 the weighted revenue is 0.175 and the battery holds; an
    # unweighted credit would give 0.05 + 0.25 = 0.30 and export.
    ctx, grid, _ = _solve(_config(rate=0.25), "minimize_cost", 0.10, confidence=1.0)
    assert _exported_kwh(ctx, grid) >= 2.0 - 1e-6
    ctx, grid, _ = _solve(_config(rate=0.25), "minimize_cost", 0.10, confidence=0.5)
    assert _exported_kwh(ctx, grid) == pytest.approx(0.0, abs=1e-6)


def test_zero_confidence_gives_no_credit() -> None:
    ctx, grid, _ = _solve(_config(rate=0.25), "minimize_cost", 0.10, confidence=0.0)
    assert _exported_kwh(ctx, grid) == pytest.approx(0.0, abs=1e-6)


def test_balanced_scales_credit_by_cost_weight() -> None:
    # Equal weights: cw = 0.5. Export 0.15 + credit 0.50 = 0.65, weighted 0.325,
    # beats 0.20. Without the credit 0.075 does not.
    ctx, grid, _ = _solve(_config(rate=0.0), "balanced", export_price=0.15)
    assert _exported_kwh(ctx, grid) == pytest.approx(0.0, abs=1e-6)
    ctx, grid, _ = _solve(_config(rate=0.50), "balanced", export_price=0.15)
    assert _exported_kwh(ctx, grid) >= 2.0 - 1e-6
    # Export 0.10 + credit 0.25 = 0.35, weighted 0.175: holds. An unscaled
    # credit would give 0.05 + 0.25 = 0.30 and export.
    ctx, grid, _ = _solve(_config(rate=0.25), "balanced", export_price=0.10)
    assert _exported_kwh(ctx, grid) == pytest.approx(0.0, abs=1e-6)


def test_balanced_zero_cost_weight_gives_no_credit() -> None:
    ctx, grid, _ = _solve(
        _config(rate=0.50, cost_weight=0.0), "balanced", export_price=0.15
    )
    assert _exported_kwh(ctx, grid) == pytest.approx(0.0, abs=1e-6)
