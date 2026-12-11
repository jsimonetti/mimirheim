"""Tests for the battery's grid-origin pool (stored grid energy tax refund).

Device-level tests drive the pool with fixed charge and discharge and an
objective that rewards attributed export, so the solver pushes the pool to its
limits. They check that the pool follows the lowest efficiencies, stays within
the SOC, and stays feasible with minimum SOC, SOS2 curves and a shared mode.
"""

from datetime import UTC, datetime, timedelta

import pytest

from mimirheim.config.schema import BatteryConfig, GridConfig, MimirheimConfig
from mimirheim.core import model_builder
from mimirheim.core.bundle import BatteryInputs, SolveBundle
from mimirheim.core.context import ModelContext
from mimirheim.core.solver_backend import CBCSolverBackend
from mimirheim.devices.battery import Battery
from mimirheim.devices.grid import Grid


def _config(**overrides: object) -> BatteryConfig:
    data: dict = {
        "capacity_kwh": 10.0,
        "charge_segments": [{"power_max_kw": 4.0, "efficiency": 1.0}],
        "discharge_segments": [{"power_max_kw": 4.0, "efficiency": 1.0}],
        "stored_energy_tax_refund": True,
    }
    data.update(overrides)
    return BatteryConfig.model_validate(data)


def _battery(
    config: BatteryConfig, soc: float, pool0: float, horizon: int = 4
) -> tuple[ModelContext, Battery]:
    ctx = ModelContext(solver=CBCSolverBackend(), horizon=horizon, dt=0.25)
    bat = Battery(name="bat", config=config)
    bat.add_variables(ctx)
    bat.add_constraints(ctx, inputs=BatteryInputs(soc_kwh=soc), grid_origin_pool_kwh=pool0)
    return ctx, bat


def _fix(ctx: ModelContext, bat: Battery, charge: list[float], discharge: list[float]) -> None:
    for t in ctx.T:
        ctx.solver.add_constraint(bat.charge_ac_kw(t) == charge[t])
        ctx.solver.add_constraint(bat.discharge_ac_kw(t) == discharge[t])


def _maximise_pool_use(ctx: ModelContext, bat: Battery) -> None:
    # Reward attributed charge and export so the solver pushes both to their bounds.
    ctx.solver.set_objective_minimize(
        sum(-bat.grid_in[t] - 10.0 * bat.grid_out[t] for t in ctx.T)
    )


def test_no_pool_variables_when_flag_off() -> None:
    ctx, bat = _battery(_config(stored_energy_tax_refund=False), soc=5.0, pool0=0.0)
    assert bat.grid_pool == {}


def test_no_pool_variables_without_starting_pool() -> None:
    ctx = ModelContext(solver=CBCSolverBackend(), horizon=4, dt=0.25)
    bat = Battery(name="bat", config=_config())
    bat.add_variables(ctx)
    bat.add_constraints(ctx, inputs=BatteryInputs(soc_kwh=5.0))
    assert bat.grid_pool == {}


def test_pool_grows_at_lowest_charge_efficiency() -> None:
    cfg = _config(
        charge_segments=[
            {"power_max_kw": 2.0, "efficiency": 0.95},
            {"power_max_kw": 2.0, "efficiency": 0.9},
        ]
    )
    ctx, bat = _battery(cfg, soc=0.0, pool0=0.0)
    for t in ctx.T:
        ctx.solver.add_constraint(bat.charge_seg[t, 0] == 2.0)
        ctx.solver.add_constraint(bat.charge_seg[t, 1] == 0.0)
        ctx.solver.add_constraint(bat.discharge_ac_kw(t) == 0.0)
    _maximise_pool_use(ctx, bat)
    ctx.solver.solve()
    # 2 kW for 0.25 h at the lowest efficiency 0.9 = 0.45 kWh per step.
    for t in ctx.T:
        assert ctx.solver.var_value(bat.grid_pool[t]) == pytest.approx(0.45 * (t + 1), abs=1e-6)


def test_export_limited_by_pool_and_discharge_efficiency() -> None:
    cfg = _config(discharge_segments=[{"power_max_kw": 4.0, "efficiency": 0.8}])
    ctx, bat = _battery(cfg, soc=5.0, pool0=0.4)
    _fix(ctx, bat, charge=[0.0] * 4, discharge=[4.0, 0.0, 0.0, 0.0])
    _maximise_pool_use(ctx, bat)
    ctx.solver.solve()
    # Pool 0.4 kWh in the cells delivers at most 0.4 * 0.8 = 0.32 kWh AC.
    exported_kwh = sum(ctx.solver.var_value(bat.grid_out[t]) for t in ctx.T) * 0.25
    assert exported_kwh == pytest.approx(0.32, abs=1e-6)


def _maximise_pool(ctx: ModelContext, bat: Battery) -> None:
    # Push the pool up against its SOC cap, with no export attribution allowed.
    for t in ctx.T:
        ctx.solver.add_constraint(bat.grid_out[t] == 0.0)
    ctx.solver.set_objective_minimize(sum(-bat.grid_pool[t] - bat.grid_in[t] for t in ctx.T))


def test_house_use_drains_full_pool_without_credit() -> None:
    ctx, bat = _battery(_config(min_soc_kwh=1.0), soc=3.0, pool0=3.0)
    _fix(ctx, bat, charge=[0.0] * 4, discharge=[2.0, 2.0, 2.0, 0.0])
    _maximise_pool(ctx, bat)
    ctx.solver.solve()
    # SOC 3.0 -> 2.5 -> 2.0 -> 1.5 -> 1.5; the pool is held at the SOC cap, so
    # every discharge step must be drained as house use (2 kW).
    expected_soc = [2.5, 2.0, 1.5, 1.5]
    for t in ctx.T:
        assert ctx.solver.var_value(bat.grid_pool[t]) == pytest.approx(expected_soc[t], abs=1e-6)
    for t in range(3):
        assert ctx.solver.var_value(bat.grid_house[t]) == pytest.approx(2.0, abs=1e-6)


def test_pool_capped_by_soc_with_mixed_efficiencies() -> None:
    cfg = _config(
        charge_segments=[
            {"power_max_kw": 2.0, "efficiency": 0.98},
            {"power_max_kw": 2.0, "efficiency": 0.9},
        ],
        discharge_segments=[
            {"power_max_kw": 2.0, "efficiency": 0.97},
            {"power_max_kw": 2.0, "efficiency": 0.85},
        ],
    )
    ctx, bat = _battery(cfg, soc=2.0, pool0=2.0, horizon=6)
    _fix(ctx, bat, charge=[4.0, 0.0, 2.0, 0.0, 0.0, 0.0], discharge=[0.0, 3.0, 0.0, 1.0, 2.0, 1.0])
    _maximise_pool(ctx, bat)
    status = ctx.solver.solve()
    assert status in ("optimal", "feasible")
    for t in ctx.T:
        assert ctx.solver.var_value(bat.grid_pool[t]) <= ctx.solver.var_value(bat.soc[t]) + 1e-6
    # Step 0 charges 4 kW: the pool gains at most 4 x 0.25 x 0.9 = 0.9 kWh.
    assert ctx.solver.var_value(bat.grid_pool[0]) == pytest.approx(2.9, abs=1e-6)


def _sos2_config() -> BatteryConfig:
    return BatteryConfig.model_validate(
        {
            "capacity_kwh": 10.0,
            "stored_energy_tax_refund": True,
            "charge_efficiency_curve": [
                {"power_kw": 0.0, "efficiency": 0.5},
                {"power_kw": 2.0, "efficiency": 0.96},
                {"power_kw": 4.0, "efficiency": 0.92},
            ],
            "discharge_efficiency_curve": [
                {"power_kw": 0.0, "efficiency": 0.5},
                {"power_kw": 4.0, "efficiency": 0.93},
            ],
        }
    )


def test_sos2_pool_charge_uses_positive_power_minimum() -> None:
    ctx, bat = _battery(_sos2_config(), soc=4.0, pool0=4.0)
    _fix(ctx, bat, charge=[2.0, 0.0, 0.0, 0.0], discharge=[0.0] * 4)
    _maximise_pool(ctx, bat)
    assert ctx.solver.solve() in ("optimal", "feasible")
    # 4 + 2 kW x 0.25 h x 0.92 (not the 0.5 of the zero-power breakpoint).
    assert ctx.solver.var_value(bat.grid_pool[0]) == pytest.approx(4.46, abs=1e-6)


def test_sos2_pool_export_uses_discharge_minimum() -> None:
    ctx, bat = _battery(_sos2_config(), soc=4.0, pool0=0.4)
    _fix(ctx, bat, charge=[0.0] * 4, discharge=[4.0, 0.0, 0.0, 0.0])
    _maximise_pool_use(ctx, bat)
    assert ctx.solver.solve() in ("optimal", "feasible")
    exported_kwh = sum(ctx.solver.var_value(bat.grid_out[t]) for t in ctx.T) * 0.25
    assert exported_kwh == pytest.approx(0.4 * 0.93, abs=1e-6)


# --- system coupling --------------------------------------------------------------

def _two_batteries_with_grid(
    import_kw: float, export_kw: float, charge_kw: float, discharge_kw: float
) -> tuple[ModelContext, list[Battery]]:
    ctx = ModelContext(solver=CBCSolverBackend(), horizon=1, dt=0.25)
    grid = Grid(GridConfig(import_limit_kw=20.0, export_limit_kw=20.0))
    grid.add_variables(ctx)
    grid.add_constraints(ctx, inputs=None)
    bats = [Battery(name=n, config=_config()) for n in ("a", "b")]
    for b in bats:
        b.add_variables(ctx)
        b.add_constraints(ctx, inputs=BatteryInputs(soc_kwh=5.0), grid_origin_pool_kwh=5.0)
        ctx.solver.add_constraint(b.charge_ac_kw(0) == charge_kw)
        ctx.solver.add_constraint(b.discharge_ac_kw(0) == discharge_kw)
    ctx.solver.add_constraint(grid.import_[0] == import_kw)
    ctx.solver.add_constraint(grid.export_[0] == export_kw)
    model_builder._add_grid_origin_coupling(ctx, grid, bats)
    ctx.solver.set_objective_minimize(sum(-b.grid_in[0] - b.grid_out[0] for b in bats))
    ctx.solver.solve()
    return ctx, bats


def test_import_shared_between_batteries() -> None:
    # 1 kWh import (4 kW x 0.25 h) and PV charge two batteries 4 kW each.
    ctx, bats = _two_batteries_with_grid(import_kw=4.0, export_kw=0.0, charge_kw=4.0, discharge_kw=0.0)
    total = sum(ctx.solver.var_value(b.grid_in[0]) for b in bats)
    assert total == pytest.approx(4.0, abs=1e-6)


def test_pv_only_charging_attributes_nothing() -> None:
    ctx, bats = _two_batteries_with_grid(import_kw=0.0, export_kw=0.0, charge_kw=2.0, discharge_kw=0.0)
    assert all(ctx.solver.var_value(b.grid_in[0]) == pytest.approx(0.0, abs=1e-9) for b in bats)


def test_credited_export_shared_between_batteries() -> None:
    ctx, bats = _two_batteries_with_grid(import_kw=0.0, export_kw=3.0, charge_kw=0.0, discharge_kw=4.0)
    total = sum(ctx.solver.var_value(b.grid_out[0]) for b in bats)
    assert total == pytest.approx(3.0, abs=1e-6)


def test_coupling_added_before_care_probe(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []
    real_coupling = model_builder._add_grid_origin_coupling
    real_probe = model_builder._probe_care_targets

    def coupling(*args: object, **kwargs: object) -> None:
        calls.append("coupling")
        real_coupling(*args, **kwargs)

    def probe(*args: object, **kwargs: object) -> float:
        calls.append("probe")
        return real_probe(*args, **kwargs)

    monkeypatch.setattr(model_builder, "_add_grid_origin_coupling", coupling)
    monkeypatch.setattr(model_builder, "_probe_care_targets", probe)
    t0 = datetime(2027, 1, 5, 12, tzinfo=UTC)
    config = MimirheimConfig.model_validate(
        {
            "mqtt": {"host": "localhost"},
            "grid": {
                "import_limit_kw": 20.0,
                "export_limit_kw": 20.0,
                "stored_energy_tax_refund_eur_per_kwh": 0.1,
            },
            "batteries": {
                "home": {
                    "capacity_kwh": 10.0,
                    "min_soc_kwh": 1.0,
                    "charge_segments": [{"power_max_kw": 5.0, "efficiency": 1.0}],
                    "discharge_segments": [{"power_max_kw": 5.0, "efficiency": 1.0}],
                    "stored_energy_tax_refund": True,
                    "soc_ratchet": {"enabled": True, "target_pct": 97.0, "hold_hours": 0.0},
                }
            },
            "static_loads": {"base": {}},
        }
    )
    bundle = SolveBundle(
        solve_time_utc=t0,
        horizon_prices=[0.2] * 8,
        horizon_export_prices=[0.05] * 8,
        horizon_confidence=[1.0] * 8,
        pv_forecast=[0.0] * 8,
        base_load_forecast=[0.5] * 8,
        static_load_forecasts={"base": [0.5] * 8},
        battery_inputs={
            "home": BatteryInputs(
                soc_kwh=9.0,
                grid_origin_kwh=2.0,
                last_full_utc=t0 - timedelta(days=7) + timedelta(minutes=15),
            )
        },
    )
    result = model_builder.build_and_solve(bundle, config)
    assert calls == ["coupling", "probe"]
    assert result.solve_status in ("optimal", "feasible")


def test_two_batteries_shared_mode_with_floors_solves() -> None:
    # Two batteries share one direction binary; both have operating floors.
    battery = {
        "capacity_kwh": 10.0,
        "min_soc_kwh": 1.0,
        "charge_segments": [{"power_max_kw": 4.0, "efficiency": 0.95}],
        "discharge_segments": [{"power_max_kw": 4.0, "efficiency": 0.95}],
        "min_charge_kw": 1.0,
        "min_discharge_kw": 1.0,
        "stored_energy_tax_refund": True,
    }
    config = MimirheimConfig.model_validate(
        {
            "mqtt": {"host": "localhost"},
            "grid": {
                "import_limit_kw": 20.0,
                "export_limit_kw": 20.0,
                "stored_energy_tax_refund_eur_per_kwh": 0.1,
            },
            "batteries": {"a": battery, "b": battery},
            "static_loads": {"base": {}},
        }
    )
    t0 = datetime(2027, 1, 5, 0, tzinfo=UTC)
    prices = [0.1] * 4 + [0.4] * 4
    bundle = SolveBundle(
        solve_time_utc=t0,
        horizon_prices=prices,
        horizon_export_prices=[p - 0.05 for p in prices],
        horizon_confidence=[1.0] * 8,
        pv_forecast=[0.0] * 8,
        base_load_forecast=[0.5] * 8,
        static_load_forecasts={"base": [0.5] * 8},
        battery_inputs={
            "a": BatteryInputs(soc_kwh=5.0, grid_origin_kwh=5.0),
            "b": BatteryInputs(soc_kwh=2.0, grid_origin_kwh=0.0),
        },
    )
    result = model_builder.build_and_solve(bundle, config)
    assert result.solve_status in ("optimal", "feasible")


def test_oversized_pool_is_capped_once_at_soc(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[float | None] = []
    real = Battery.add_constraints

    def spy(self: Battery, ctx: ModelContext, inputs: BatteryInputs, **kwargs: object) -> None:
        seen.append(kwargs.get("grid_origin_pool_kwh"))  # type: ignore[arg-type]
        real(self, ctx, inputs, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(Battery, "add_constraints", spy)
    battery = {
        "capacity_kwh": 10.0,
        "charge_segments": [
            {"power_max_kw": 2.0, "efficiency": 0.98},
            {"power_max_kw": 2.0, "efficiency": 0.9},
        ],
        "discharge_segments": [
            {"power_max_kw": 2.0, "efficiency": 0.97},
            {"power_max_kw": 2.0, "efficiency": 0.85},
        ],
        "stored_energy_tax_refund": True,
    }
    config = MimirheimConfig.model_validate(
        {
            "mqtt": {"host": "localhost"},
            "grid": {
                "import_limit_kw": 20.0,
                "export_limit_kw": 20.0,
                "stored_energy_tax_refund_eur_per_kwh": 0.1,
            },
            "batteries": {"home": battery},
            "static_loads": {"base": {}},
        }
    )
    bundle = SolveBundle(
        solve_time_utc=datetime(2027, 1, 5, 12, tzinfo=UTC),
        horizon_prices=[0.2] * 4,
        horizon_export_prices=[0.5] * 4,
        horizon_confidence=[1.0] * 4,
        pv_forecast=[0.0] * 4,
        base_load_forecast=[0.0] * 4,
        static_load_forecasts={"base": [0.0] * 4},
        battery_inputs={"home": BatteryInputs(soc_kwh=1.0, grid_origin_kwh=10.0)},
    )
    result = model_builder.build_and_solve(bundle, config)
    assert seen == [1.0]
    assert result.solve_status in ("optimal", "feasible")
