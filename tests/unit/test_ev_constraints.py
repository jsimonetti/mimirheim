"""Unit tests for mimirheim/devices/ev.py — EV charger device variables and constraints.

All tests must fail before the implementation exists (TDD). Tests use a real
HighsSolverBackend and ModelContext with T=8, dt=0.25 (2-hour horizon).
"""

from datetime import UTC, datetime, timedelta

import pytest

from mimirheim.config.schema import EfficiencySegment, EvConfig
from mimirheim.core.bundle import EvInputs
from mimirheim.core.context import ModelContext
from mimirheim.core.model_builder import build_and_solve
from mimirheim.core.solver_backend import HighsSolverBackend
from mimirheim.devices.ev import EvDevice
from tests.validator_support import bundle, household


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _seg(power_max_kw: float, efficiency: float = 1.0) -> EfficiencySegment:
    return EfficiencySegment(power_max_kw=power_max_kw, efficiency=efficiency)


def _config(
    capacity_kwh: float = 40.0,
    min_soc_kwh: float = 5.0,
    charge_segs: list[EfficiencySegment] | None = None,
    discharge_segs: list[EfficiencySegment] | None = None,
    wear_cost: float = 0.0,
    min_charge_kw: float | None = None,
    min_discharge_kw: float | None = None,
    reduce_charge_above_soc_kwh: float | None = None,
    reduce_charge_min_kw: float | None = None,
) -> EvConfig:
    return EvConfig(
        capacity_kwh=capacity_kwh,
        min_soc_kwh=min_soc_kwh,
        charge_segments=charge_segs or [_seg(7.4)],
        discharge_segments=discharge_segs if discharge_segs is not None else [],
        wear_cost_eur_per_kwh=wear_cost,
        min_charge_kw=min_charge_kw,
        min_discharge_kw=min_discharge_kw,
        reduce_charge_above_soc_kwh=reduce_charge_above_soc_kwh,
        reduce_charge_min_kw=reduce_charge_min_kw,
    )


def _now() -> datetime:
    return datetime.now(UTC)


def _inputs(
    soc_kwh: float = 15.0,
    available: bool = True,
    target_soc_kwh: float | None = None,
    window_latest: datetime | None = None,
) -> EvInputs:
    return EvInputs(
        soc_kwh=soc_kwh,
        available=available,
        target_soc_kwh=target_soc_kwh,
        window_latest=window_latest,
    )


def _make_ctx(horizon: int = 8) -> ModelContext:
    return ModelContext(solver=HighsSolverBackend(), horizon=horizon, dt=0.25)


# ---------------------------------------------------------------------------
# Availability gate
# ---------------------------------------------------------------------------


def test_ev_not_plugged_zero_charge() -> None:
    """When available=False, all charge power must be zero at every step."""
    ctx = _make_ctx()
    ev = EvDevice(name="ev", config=_config())
    ev.add_variables(ctx)
    ev.add_constraints(ctx, inputs=_inputs(available=False), solve_time_utc=_now())

    ctx.solver.set_objective_minimize(-ev.charge_seg[0, 0])
    ctx.solver.solve()

    for t in ctx.T:
        assert ctx.solver.var_value(ev.charge_seg[t, 0]) < 1e-6, (
            f"step {t}: expected zero charge when EV not plugged"
        )


# ---------------------------------------------------------------------------
# SOC tracking and window constraint
# ---------------------------------------------------------------------------


def test_ev_reaches_target_soc_within_window() -> None:
    """SOC must reach target_soc_kwh by window_latest step."""
    solve_time = _now()
    # window_latest is 1.5 hours ahead → step index = 1.5 / 0.25 = 6
    window_latest = solve_time + timedelta(hours=1.5)
    ctx = _make_ctx()
    ev = EvDevice(
        name="ev",
        config=_config(
            capacity_kwh=60.0,
            charge_segs=[_seg(11.0)],
        ),
    )
    ev.add_variables(ctx)
    ev.add_constraints(
        ctx,
        inputs=_inputs(
            soc_kwh=10.0,
            available=True,
            target_soc_kwh=20.0,
            window_latest=window_latest,
        ),
        solve_time_utc=solve_time,
    )
    ctx.solver.set_objective_minimize(ev.charge_seg[0, 0])
    status = ctx.solver.solve()
    assert status in ("optimal", "feasible")
    assert ctx.solver.var_value(ev.soc[6]) >= 20.0 - 1e-6


def test_ev_soc_respects_capacity() -> None:
    """SOC must never exceed capacity_kwh."""
    ctx = _make_ctx()
    ev = EvDevice(
        name="ev",
        config=_config(capacity_kwh=30.0, charge_segs=[_seg(20.0)]),
    )
    ev.add_variables(ctx)
    ev.add_constraints(ctx, inputs=_inputs(soc_kwh=25.0), solve_time_utc=_now())

    obj = ev.soc[0]
    for t in range(1, 8):
        obj = obj + ev.soc[t]
    ctx.solver.set_objective_minimize(-obj)
    ctx.solver.solve()

    for t in ctx.T:
        assert ctx.solver.var_value(ev.soc[t]) <= 30.0 + 1e-6


def test_ev_soc_respects_min_soc() -> None:
    """SOC must never fall below min_soc_kwh."""
    ctx = _make_ctx()
    ev = EvDevice(
        name="ev",
        config=_config(
            min_soc_kwh=5.0,
            discharge_segs=[_seg(11.0)],
        ),
    )
    ev.add_variables(ctx)
    ev.add_constraints(ctx, inputs=_inputs(soc_kwh=20.0), solve_time_utc=_now())

    obj = ev.soc[0]
    for t in range(1, 8):
        obj = obj + ev.soc[t]
    ctx.solver.set_objective_minimize(obj)
    ctx.solver.solve()

    for t in ctx.T:
        assert ctx.solver.var_value(ev.soc[t]) >= 5.0 - 1e-6


# ---------------------------------------------------------------------------
# Discharge segments optional
# ---------------------------------------------------------------------------


def test_ev_no_discharge_without_discharge_segments() -> None:
    """When discharge_segments=[], no discharge variables must be added."""
    ctx = _make_ctx()
    ev = EvDevice(name="ev", config=_config(discharge_segs=[]))
    ev.add_variables(ctx)
    # discharge_seg dict must be empty
    assert len(ev.discharge_seg) == 0


# ---------------------------------------------------------------------------
# Terminal SOC value
# ---------------------------------------------------------------------------


def test_ev_charge_only_has_no_stored_energy() -> None:
    """A plugged-in charge-only EV has no stored energy for the objective.

    The terminal value prices stored energy at the average import price
    because it can displace grid import later. A charge-only car can never
    return energy to the house, so valuing its SOC would reward charging past
    the target whenever the price is below the horizon average.
    """
    ctx = _make_ctx()
    ev = EvDevice(name="ev", config=_config(discharge_segs=[]))
    ev.add_variables(ctx)
    ev.add_constraints(ctx, inputs=_inputs(available=True), solve_time_utc=_now())

    assert ev.stored_energy(ctx) is None


def test_ev_v2h_has_stored_energy() -> None:
    """The stored energy of a plugged-in V2H EV is its SOC at the last step."""
    ctx = _make_ctx()
    ev = EvDevice(name="ev", config=_config(discharge_segs=[_seg(7.4)]))
    ev.add_variables(ctx)
    ev.add_constraints(ctx, inputs=_inputs(available=True), solve_time_utc=_now())

    stored = ev.stored_energy(ctx)
    assert stored is not None
    assert stored.final_kwh is ev.soc[ctx.T[-1]]


# ---------------------------------------------------------------------------
# Wear cost
# ---------------------------------------------------------------------------


def test_ev_wear_cost_suppresses_cycling() -> None:
    """With a very high wear cost and flat prices, throughput must be near zero."""
    ctx = _make_ctx()
    ev = EvDevice(
        name="ev",
        config=_config(
            charge_segs=[_seg(7.4, efficiency=0.95)],
            discharge_segs=[_seg(7.4, efficiency=0.95)],
            wear_cost=100.0,
        ),
    )
    ev.add_variables(ctx)
    ev.add_constraints(ctx, inputs=_inputs(soc_kwh=15.0), solve_time_utc=_now())

    obj = ev.objective_terms(0)
    for t in range(1, 8):
        obj = obj + ev.objective_terms(t)
    ctx.solver.set_objective_minimize(obj)
    ctx.solver.solve()

    total_throughput = sum(
        ctx.solver.var_value(ev.charge_seg[t, 0])
        for t in ctx.T
    )
    assert total_throughput < 1e-6


# ---------------------------------------------------------------------------
# net_power sign convention
# ---------------------------------------------------------------------------


def test_ev_net_power_sign() -> None:
    """Charging gives negative net_power; discharging gives positive."""
    ctx = _make_ctx(horizon=1)
    ev = EvDevice(
        name="ev",
        config=_config(discharge_segs=[_seg(7.4)]),
    )
    ev.add_variables(ctx)
    ev.add_constraints(ctx, inputs=_inputs(soc_kwh=20.0), solve_time_utc=_now())

    ctx.solver.add_constraint(ev.charge_seg[0, 0] == 3.0)
    ctx.solver.add_constraint(ev.discharge_seg[0, 0] == 0.0)
    ctx.solver.set_objective_minimize(ev.soc[0])
    ctx.solver.solve()

    charge_val = ctx.solver.var_value(ev.charge_seg[0, 0])
    discharge_val = ctx.solver.var_value(ev.discharge_seg[0, 0])
    net = discharge_val - charge_val
    assert net < 0, "charging should produce negative net power"


# ---------------------------------------------------------------------------
# Shared system direction binary — anti-roundtrip
# ---------------------------------------------------------------------------


def test_ev_set_external_mode_prevents_roundtrip() -> None:
    """With a shared mode binary, forcing ev1 to charge prevents ev2 from discharging (V2H).

    The shared mode variable is 1 (charging direction) when ev1 charges.
    ev2's V2H discharge is bounded by max_discharge * (1 - mode), which collapses
    to 0 when mode=1, preventing simultaneous charge+discharge across two EVs.
    """
    ctx = _make_ctx(horizon=1)
    ev1 = EvDevice(name="ev1", config=_config(discharge_segs=[_seg(7.4)]))
    ev2 = EvDevice(name="ev2", config=_config(discharge_segs=[_seg(7.4)]))
    ev1.add_variables(ctx)
    ev2.add_variables(ctx)

    shared_mode = {0: ctx.solver.add_var(lb=0.0, ub=1.0, integer=True)}
    ev1.set_external_mode(shared_mode)
    ev2.set_external_mode(shared_mode)

    solve_time = _now()
    ev1.add_constraints(ctx, inputs=_inputs(soc_kwh=20.0, available=True), solve_time_utc=solve_time)
    ev2.add_constraints(ctx, inputs=_inputs(soc_kwh=20.0, available=True), solve_time_utc=solve_time)

    # Force ev1 to charge at >= 3 kW. This pushes mode to 1.
    ctx.solver.add_constraint(ev1.charge_seg[0, 0] >= 3.0)
    # Try to maximise ev2 V2H discharge — should be blocked by mode=1.
    ctx.solver.set_objective_minimize(-ev2.discharge_seg[0, 0])
    ctx.solver.solve()

    assert ctx.solver.var_value(ev2.discharge_seg[0, 0]) < 1e-6, (
        "ev2 V2H discharge must be zero when ev1 is charging (shared mode=1)"
    )


def test_two_charge_only_evs_get_shared_mode_structure() -> None:
    """Two charge-only EVs accept set_external_mode without error; solve remains feasible.

    For charge-only EVs, mode[t] is not created by add_variables (has_v2h=False) and
    set_external_mode injects the shared variable, which add_constraints ignores because
    has_v2h is False. The shared variable is unconstrained but causes no infeasibility.
    """
    ctx = _make_ctx(horizon=1)
    ev1 = EvDevice(name="ev1", config=_config())
    ev2 = EvDevice(name="ev2", config=_config())
    ev1.add_variables(ctx)
    ev2.add_variables(ctx)

    shared_mode = {0: ctx.solver.add_var(lb=0.0, ub=1.0, integer=True)}
    ev1.set_external_mode(shared_mode)
    ev2.set_external_mode(shared_mode)

    solve_time = _now()
    ev1.add_constraints(ctx, inputs=_inputs(soc_kwh=20.0, available=True), solve_time_utc=solve_time)
    ev2.add_constraints(ctx, inputs=_inputs(soc_kwh=20.0, available=True), solve_time_utc=solve_time)

    ctx.solver.set_objective_minimize(ev1.charge_seg[0, 0])
    status = ctx.solver.solve()
    assert status != "infeasible"


# ---------------------------------------------------------------------------
# Minimum operating power constraints
# ---------------------------------------------------------------------------


def test_ev_min_charge_kw_enforced() -> None:
    """With min_charge_kw set on a V2H EV, solver dispatches zero or >= min_charge_kw.

    min_charge_kw requires mode[t] to exist (has_v2h=True). For charge-only EVs
    without a mode variable the constraint is not added (silently ignored).
    """
    ctx = _make_ctx(horizon=1)
    cfg = _config(discharge_segs=[_seg(7.4)], min_charge_kw=1.4)
    ev = EvDevice(name="ev", config=cfg)
    ev.add_variables(ctx)
    ev.add_constraints(ctx, inputs=_inputs(soc_kwh=20.0, available=True), solve_time_utc=_now())

    ctx.solver.add_constraint(ev.discharge_seg[0, 0] == 0.0)
    ctx.solver.set_objective_minimize(ev.charge_seg[0, 0])
    ctx.solver.solve()

    charge = ctx.solver.var_value(ev.charge_seg[0, 0])
    assert charge < 1e-6 or charge >= 1.4 - 1e-6, (
        f"charge={charge:.4f} violates min_charge_kw=1.4 (must be 0 or >= 1.4)"
    )


def test_ev_min_discharge_kw_enforced() -> None:
    """With min_discharge_kw set, solver dispatches zero or >= min_discharge_kw V2H discharge."""
    ctx = _make_ctx(horizon=1)
    cfg = _config(discharge_segs=[_seg(7.4)], min_discharge_kw=1.4)
    ev = EvDevice(name="ev", config=cfg)
    ev.add_variables(ctx)
    ev.add_constraints(ctx, inputs=_inputs(soc_kwh=20.0, available=True), solve_time_utc=_now())

    ctx.solver.add_constraint(ev.charge_seg[0, 0] == 0.0)
    ctx.solver.set_objective_minimize(ev.discharge_seg[0, 0])
    ctx.solver.solve()

    discharge = ctx.solver.var_value(ev.discharge_seg[0, 0])
    assert discharge < 1e-6 or discharge >= 1.4 - 1e-6, (
        f"discharge={discharge:.4f} violates min_discharge_kw=1.4 (must be 0 or >= 1.4)"
    )


def test_ev_min_charge_kw_none_allows_fractional() -> None:
    """With min_charge_kw=None (default), the solver can dispatch any charge value."""
    ctx = _make_ctx(horizon=1)
    cfg = _config(discharge_segs=[_seg(7.4)])
    ev = EvDevice(name="ev", config=cfg)
    ev.add_variables(ctx)
    ev.add_constraints(ctx, inputs=_inputs(soc_kwh=20.0, available=True), solve_time_utc=_now())

    ctx.solver.add_constraint(ev.discharge_seg[0, 0] == 0.0)
    ctx.solver.add_constraint(ev.charge_seg[0, 0] >= 1.0)
    ctx.solver.add_constraint(ev.charge_seg[0, 0] <= 1.0)
    ctx.solver.set_objective_minimize(ev.soc[0])
    ctx.solver.solve()

    charge = ctx.solver.var_value(ev.charge_seg[0, 0])
    assert abs(charge - 1.0) < 1e-5, (
        f"Expected fractional charge=1.0 kW without min_charge constraint, got {charge:.4f}"
    )


def test_ev_min_discharge_kw_ignored_when_no_discharge_segments() -> None:
    """min_discharge_kw is accepted but silently ignored for charge-only EVs."""
    cfg = _config(discharge_segs=[], min_discharge_kw=1.4)
    ctx = _make_ctx(horizon=1)
    ev = EvDevice(name="ev", config=cfg)
    ev.add_variables(ctx)
    ev.add_constraints(ctx, inputs=_inputs(soc_kwh=20.0, available=True), solve_time_utc=_now())

    ctx.solver.set_objective_minimize(ev.charge_seg[0, 0])
    status = ctx.solver.solve()
    assert status != "infeasible", "charge-only EV with min_discharge_kw must be feasible"


def test_ev_both_power_floors_allow_idle() -> None:
    """A V2H charger with both floors set must still be able to do nothing.

    Same defect as the battery: gating the charge floor on mode[t] and the
    discharge floor on (1 - mode[t]) leaves no assignment of mode[t] under
    which the charger can sit idle.
    """
    ctx = _make_ctx(horizon=1)
    cfg = _config(
        discharge_segs=[_seg(7.4)],
        min_charge_kw=2.0,
        min_discharge_kw=1.5,
    )
    ev = EvDevice(name="ev", config=cfg)
    ev.add_variables(ctx)
    ev.add_constraints(ctx, inputs=_inputs(soc_kwh=20.0), solve_time_utc=_now())

    total_charge = sum(ev.charge_seg[0, i] for i in range(len(cfg.charge_segments)))
    total_discharge = sum(
        ev.discharge_seg[0, i] for i in range(len(cfg.discharge_segments))
    )
    ctx.solver.set_objective_minimize(total_charge + total_discharge)
    assert ctx.solver.solve() in ("optimal", "feasible")

    charge = ctx.solver.var_value(ev.charge_seg[0, 0])
    discharge = ctx.solver.var_value(ev.discharge_seg[0, 0])
    assert charge < 1e-6 and discharge < 1e-6, (
        f"V2H charger cannot idle with both floors set: charge={charge:.4f}, "
        f"discharge={discharge:.4f}"
    )


@pytest.mark.parametrize("floor", [{"min_charge_kw": 1.5}, {"min_discharge_kw": 1.5}])
def test_ev_with_one_power_floor_needs_an_idle_state_only_beside_another(
    floor: dict[str, float],
) -> None:
    """Alone, the car rests by choosing the direction without a floor.

    One integer variable per step, the direction, is then enough. When a
    neighbour can choose the direction, the car needs its own idle variable.
    """
    ctx = _make_ctx(horizon=8)
    config = _config(discharge_segs=[_seg(7.4)], **floor)

    before = ctx.solver.model_stats()[2]
    EvDevice(name="alone", config=config).add_variables(ctx)
    assert ctx.solver.model_stats()[2] == before + 8

    shared = {t: ctx.solver.add_var(lb=0.0, ub=1.0, integer=True) for t in ctx.T}
    beside = EvDevice(name="beside", config=config)
    beside.set_external_mode(shared)
    before = ctx.solver.model_stats()[2]
    beside.add_variables(ctx)
    assert ctx.solver.model_stats()[2] == before + 8


def test_ev_charge_only_honours_min_charge_kw() -> None:
    """min_charge_kw must apply to charge-only chargers, not just V2H ones.

    The floor models a hardware minimum current setpoint, which exists whether
    or not the charger can discharge. Skipping it for charge-only chargers
    silently ignores a configured value.
    """
    ctx = _make_ctx(horizon=1)
    cfg = _config(min_charge_kw=2.0)  # no discharge_segments: charge-only
    ev = EvDevice(name="ev", config=cfg)
    ev.add_variables(ctx)
    ev.add_constraints(ctx, inputs=_inputs(soc_kwh=20.0), solve_time_utc=_now())

    total_charge = sum(ev.charge_seg[0, i] for i in range(len(cfg.charge_segments)))
    ctx.solver.add_constraint(total_charge >= 0.1)
    ctx.solver.set_objective_minimize(total_charge)
    assert ctx.solver.solve() in ("optimal", "feasible")

    charge = ctx.solver.var_value(ev.charge_seg[0, 0])
    assert charge >= 2.0 - 1e-6, (
        f"charge={charge:.4f} violates min_charge_kw=2.0 on a charge-only charger"
    )


def test_ev_charge_only_can_still_idle_with_min_charge_kw() -> None:
    """A charge-only charger with a floor must remain able to draw nothing."""
    ctx = _make_ctx(horizon=1)
    cfg = _config(min_charge_kw=2.0)
    ev = EvDevice(name="ev", config=cfg)
    ev.add_variables(ctx)
    ev.add_constraints(ctx, inputs=_inputs(soc_kwh=20.0), solve_time_utc=_now())

    total_charge = sum(ev.charge_seg[0, i] for i in range(len(cfg.charge_segments)))
    ctx.solver.set_objective_minimize(total_charge)
    assert ctx.solver.solve() in ("optimal", "feasible")

    charge = ctx.solver.var_value(ev.charge_seg[0, 0])
    assert charge < 1e-6, f"charge-only charger cannot idle: charge={charge:.4f}"


# ---------------------------------------------------------------------------
# Charge derating (ev-charge-taper ticket 02)
# ---------------------------------------------------------------------------


def _config_with_charge_derating(
    reduce_charge_above_soc_kwh: float,
    reduce_charge_min_kw: float,
    capacity_kwh: float = 40.0,
    min_soc_kwh: float = 5.0,
    charge_segs: list[EfficiencySegment] | None = None,
    min_charge_kw: float | None = None,
) -> EvConfig:
    return _config(
        capacity_kwh=capacity_kwh,
        min_soc_kwh=min_soc_kwh,
        charge_segs=charge_segs or [_seg(11.0)],
        min_charge_kw=min_charge_kw,
        reduce_charge_above_soc_kwh=reduce_charge_above_soc_kwh,
        reduce_charge_min_kw=reduce_charge_min_kw,
    )


def test_ev_charge_derating_no_effect_below_threshold() -> None:
    """Below reduce_charge_above_soc_kwh, delivered power is unaffected."""
    ctx = _make_ctx(horizon=1)
    cfg = _config_with_charge_derating(
        reduce_charge_above_soc_kwh=30.0, reduce_charge_min_kw=2.0
    )
    ev = EvDevice(name="ev", config=cfg)
    ev.add_variables(ctx)
    ev.add_constraints(ctx, inputs=_inputs(soc_kwh=25.0), solve_time_utc=_now())

    ctx.solver.set_objective_minimize(-ev.charge_seg[0, 0])
    ctx.solver.solve()

    charged = ctx.solver.var_value(ev.charge_seg[0, 0])
    assert charged > 10.9, f"Expected ~11 kW below derating threshold, got {charged:.4f}"


def test_ev_charge_derating_limits_power_near_full() -> None:
    """Above reduce_charge_above_soc_kwh, delivered power is capped by the linear bound.

    capacity=40, reduce_charge_above=30, reduce_charge_min=2, max=11:
    slope = (2 - 11) / (40 - 30) = -0.9 kW/kWh
    At soc_prev=35: ceiling = 11 + (-0.9) * (35 - 30) = 11 - 4.5 = 6.5 kW
    """
    ctx = _make_ctx(horizon=1)
    cfg = _config_with_charge_derating(
        reduce_charge_above_soc_kwh=30.0, reduce_charge_min_kw=2.0
    )
    ev = EvDevice(name="ev", config=cfg)
    ev.add_variables(ctx)
    ev.add_constraints(ctx, inputs=_inputs(soc_kwh=35.0), solve_time_utc=_now())

    ctx.solver.set_objective_minimize(-ev.charge_seg[0, 0])
    ctx.solver.solve()

    charged = ctx.solver.var_value(ev.charge_seg[0, 0])
    assert abs(charged - 6.5) < 0.01, (
        f"Expected 6.5 kW charge at SOC=35 kWh (derating), got {charged:.4f}"
    )


def test_ev_charge_derating_reaches_target_sooner_than_undiscounted_plan() -> None:
    """A target near capacity_kwh forces earlier charging when derating is configured.

    Without derating the full 11 kW is available right up to capacity_kwh, so an
    objective that prefers charging as late as possible (minimising sum(t * power))
    can wait until the final steps. With derating active, the power available near
    capacity_kwh is far lower, so the same objective is forced to shift charging to
    earlier steps to still reach the target in time.
    """
    solve_time = _now()
    horizon = 40  # 10 hours at 15-minute steps
    window_latest = solve_time + timedelta(hours=10)

    def _first_charging_step(derated: bool) -> int:
        ctx = _make_ctx(horizon=horizon)
        cfg = (
            _config_with_charge_derating(
                reduce_charge_above_soc_kwh=30.0, reduce_charge_min_kw=2.0
            )
            if derated
            else _config(capacity_kwh=40.0, min_soc_kwh=5.0, charge_segs=[_seg(11.0)])
        )
        ev = EvDevice(name="ev", config=cfg)
        ev.add_variables(ctx)
        ev.add_constraints(
            ctx,
            inputs=_inputs(
                soc_kwh=5.0, target_soc_kwh=38.0, window_latest=window_latest
            ),
            solve_time_utc=solve_time,
        )
        # Prefer charging as late as possible; only the reachability constraint
        # and (when present) the derate ceiling force charging earlier.
        obj = sum(-t * ev.charge_seg[t, 0] for t in ctx.T)
        ctx.solver.set_objective_minimize(obj)
        status = ctx.solver.solve()
        assert status in ("optimal", "feasible")
        assert ctx.solver.var_value(ev.soc[ctx.T[-1]]) >= 38.0 - 1e-6

        for t in ctx.T:
            if ctx.solver.var_value(ev.charge_seg[t, 0]) > 1e-3:
                return t
        raise AssertionError("expected at least one charging step")

    first_step_plain = _first_charging_step(derated=False)
    first_step_derated = _first_charging_step(derated=True)

    assert first_step_derated < first_step_plain, (
        f"derated plan should start charging earlier: derated starts at step "
        f"{first_step_derated}, plain plan starts at step {first_step_plain}"
    )


def test_ev_min_charge_kw_floor_enforced_in_normal_derate_zone() -> None:
    """Below the SOC where the derate ceiling crosses min_charge_kw, the floor still holds.

    capacity=40, reduce_charge_above=30, reduce_charge_min=2, max=11, min_charge_kw=4:
    at soc_prev=25 (below reduce_charge_above_soc_kwh) the ceiling is 11 kW, well
    above the 4 kW floor, so the normal all-or-nothing floor must still apply.
    """
    ctx = _make_ctx(horizon=1)
    cfg = _config_with_charge_derating(
        reduce_charge_above_soc_kwh=30.0,
        reduce_charge_min_kw=2.0,
        min_charge_kw=4.0,
    )
    ev = EvDevice(name="ev", config=cfg)
    ev.add_variables(ctx)
    ev.add_constraints(ctx, inputs=_inputs(soc_kwh=25.0), solve_time_utc=_now())

    ctx.solver.add_constraint(ev.charge_seg[0, 0] >= 0.1)
    ctx.solver.add_constraint(ev.charge_seg[0, 0] <= 3.9)
    status = ctx.solver.solve()
    assert status == "infeasible", (
        "charge in (0, min_charge_kw) must be infeasible in the normal zone"
    )


def test_ev_min_charge_kw_floor_relaxed_in_derated_zone() -> None:
    """Where the derate ceiling falls below min_charge_kw, the floor is relaxed.

    capacity=40, reduce_charge_above=30, reduce_charge_min=2, max=11, min_charge_kw=4:
    slope = (2 - 11) / (40 - 30) = -0.9 kW/kWh
    At soc_prev=38: ceiling = 11 - 0.9 * (38 - 30) = 3.8 kW, below the 4 kW floor.
    A delivered power of 3.0 kW (below the floor, below the ceiling) must be feasible.
    """
    ctx = _make_ctx(horizon=1)
    cfg = _config_with_charge_derating(
        reduce_charge_above_soc_kwh=30.0,
        reduce_charge_min_kw=2.0,
        min_charge_kw=4.0,
    )
    ev = EvDevice(name="ev", config=cfg)
    ev.add_variables(ctx)
    ev.add_constraints(ctx, inputs=_inputs(soc_kwh=38.0), solve_time_utc=_now())

    ctx.solver.add_constraint(ev.charge_seg[0, 0] == 3.0)
    status = ctx.solver.solve()
    assert status in ("optimal", "feasible"), (
        "charge below min_charge_kw must be feasible in the derated zone"
    )
    assert abs(ctx.solver.var_value(ev.charge_seg[0, 0]) - 3.0) < 1e-6


@pytest.mark.parametrize("available", [True, False])
@pytest.mark.parametrize("discharges", [True, False])
def test_only_a_car_that_is_plugged_in_has_a_published_charge(
    available: bool, discharges: bool
) -> None:
    """The solver does not track the charge of an absent car, so its value there means nothing."""
    segments = [{"power_max_kw": 7.0, "efficiency": 1.0}]
    car = {"capacity_kwh": 20.0, "charge_segments": segments}
    config = household(ev_chargers={"car": car | ({"discharge_segments": segments} if discharges else {})})
    inputs = bundle(4, ev_inputs={"car": {"soc_kwh": 8.0, "available": available}})
    charges = [step.devices["car"].soc_kwh for step in build_and_solve(inputs, config).schedule]
    if available:
        assert all(kwh is not None for kwh in charges)
    else:
        assert charges == [None] * 4
