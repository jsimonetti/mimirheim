"""model_builder — assembles and solves the MILP for one mimirheim cycle.

This module is the entry point for the solver pipeline. The single public
function ``build_and_solve`` takes a ``SolveBundle`` (runtime inputs) and a
``MimirheimConfig`` (static configuration), constructs the full MILP model, solves
it, and returns a ``SolveResult``.

``build_and_solve`` is a **pure function**: it has no side effects, no I/O,
and no shared mutable state. It does not log, write files, or publish to MQTT.
Callers are responsible for all of those actions.

The ``debug_dump`` helper is also defined here but is called by the solve loop
in ``__main__``, not inside ``build_and_solve``.

This module imports from ``mimirheim.core``, ``mimirheim.config``, and ``mimirheim.devices``
but never from ``mimirheim.io``.
"""

import json
import logging
import time
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from mimirheim.config.schema import MimirheimConfig
from mimirheim.core.bundle import (
    BatteryCareStatus,
    DeviceSetpoint,
    ScheduleStep,
    SolveBundle,
    SolveResult,
    StoredEnergyAccounting,
)
from mimirheim.core.context import ModelContext
from mimirheim.core.objective import ObjectiveBuilder
from mimirheim.core.solver_backend import CBCSolverBackend
from mimirheim.core.stored_energy import BatteryFlows, efficiency_minima, reference_accounting
from mimirheim.devices.battery import Battery
from mimirheim.devices.deferrable_load import DeferrableLoad
from mimirheim.devices.ev import EvDevice, charge_derate_line, max_charge_energy_kwh
from mimirheim.devices.grid import Grid
from mimirheim.devices.hybrid_inverter import HybridInverterDevice
from mimirheim.devices.pv import PvDevice, PvInputs, clip_forecast
from mimirheim.devices.static_load import StaticLoad, StaticLoadInputs
from mimirheim.devices.space_heating import SpaceHeatingDevice
from mimirheim.devices.thermal_boiler import ThermalBoilerDevice
from mimirheim.devices.combi_heat_pump import CombiHeatPumpDevice

logger = logging.getLogger("mimirheim.solver")

# Slack between a solver reading and a constraint built from it. CBC returns
# values a few ULPs off the true optimum, so pinning soc[t] to exactly what the
# probe reported can be marginally tighter than what the probe proved feasible.
_CARE_EPS_KWH = 1e-6


def _probe_care_targets(
    ctx: ModelContext,
    batteries: list[Battery],
    config: MimirheimConfig,
) -> float:
    """Pin each due full-charge target to a step the model can actually reach.

    Solves the model once with a purely feasibility-driven objective (minimise
    the total SOC gap between each due battery and its own target) to obtain a
    witness trajectory, then pins each battery's target to a step and hold
    length that witness already achieved. This guarantees the policy can never
    make the real solve infeasible, at the cost of occasionally under-enforcing
    a target that was in fact reachable (a bounded, self-correcting loss —
    retried next cycle).

    See README.md's "Periodic full charge (`soc_ratchet`)" section for the
    user-facing policy behaviour, and IMPLEMENTATION_DETAILS.md §8, subsection
    "Full-charge target probe (two-phase witness solve)", for why this asks
    the solver instead of computing reachability directly and why the
    objective sums per-battery gaps rather than total stored energy.

    Args:
        ctx: The solve context, with every constraint already added —
            including the grid hard caps, which are normally added by
            ``ObjectiveBuilder`` and must be in place before this runs.
        batteries: All battery devices in the model.
        config: Static configuration, for the solver budget.

    Returns:
        Seconds of the cycle's solver budget consumed. Zero when no battery had
        a target due, in which case no probe was run and the model is untouched.
    """
    due = [
        bat
        for bat in batteries
        if bat.care is not None
        and bat.care.deadline_step is not None
        and bat.care.full_target_kwh is not None
    ]
    if not due:
        return 0.0

    # A third of the cycle, so the two-phase minimize_consumption strategy
    # still has a workable half left after this. The probe carries no prices,
    # so it normally finishes far inside that.
    budget = config.solver.time_limit_seconds / 3.0
    started = time.monotonic()

    gap_sum: Any = None
    for bat in due:
        assert bat.care is not None and bat.care.full_target_kwh is not None
        for t in ctx.T:
            if t < bat.care.deadline_step:
                continue
            gap = ctx.solver.add_var(lb=0.0, ub=bat.config.capacity_kwh)
            ctx.solver.add_constraint(gap >= bat.care.full_target_kwh - bat.soc[t])
            gap_sum = gap if gap_sum is None else gap_sum + gap

    if gap_sum is None:
        return time.monotonic() - started

    ctx.solver.set_objective_minimize(gap_sum)
    status = ctx.solver.solve(time_limit_seconds=budget)
    elapsed = time.monotonic() - started

    if status == "infeasible":
        # No witness, so nothing is imposed. Either the model is already
        # unsatisfiable for reasons unrelated to this policy — in which case
        # the caller's solve will report that — or the probe ran out of time,
        # which says nothing about what is reachable.
        logger.warning(
            "Full-charge probe produced no trajectory (%s); leaving the target "
            "unenforced for %s.",
            "model is infeasible"
            if getattr(ctx.solver, "last_status_proved_infeasible", False)
            else "no solution within the probe budget",
            ", ".join(bat.name for bat in due),
        )
        return elapsed

    for bat in due:
        assert bat.care is not None and bat.care.full_target_kwh is not None
        target = bat.care.full_target_kwh
        window = [t for t in ctx.T if t >= bat.care.deadline_step]
        witness = {t: ctx.solver.var_value(bat.soc[t]) for t in window}

        # Tolerance on the way in, and the enforced value is then taken from
        # the witness rather than from the target, so a constraint is never
        # imposed that the witness itself does not meet. That is the one
        # guarantee this function exists to provide, and it has to survive a
        # target that sits on the variable's upper bound.
        reached = [t for t in window if witness[t] >= target - _CARE_EPS_KWH]
        if reached:
            start = reached[0]
            # soc[t] is measured at step boundaries, so a hold of H intervals
            # needs H + 1 consecutive boundaries at the target (one extra
            # unless the battery arrived already full). See README.md's
            # "Periodic full charge (soc_ratchet)" section for the full
            # boundaries-vs-intervals reasoning.
            arrived_full = (
                start == 0
                and bat.initial_soc_kwh is not None
                and bat.initial_soc_kwh >= target - _CARE_EPS_KWH
            )
            want = max(1, bat.care.hold_steps + (0 if arrived_full else 1))
            run = [start]
            for t in range(start + 1, start + want):
                if t not in witness or witness[t] < target - _CARE_EPS_KWH:
                    break
                run.append(t)
            # Capped at what was asked: a battery that arrived full with a
            # hold of 0 still has soc[0] pinned, which is one interval held,
            # but it was asked for a touch and a touch reports 0.
            intervals = min(bat.care.hold_steps, len(run) - (0 if arrived_full else 1))
            run_min = min(witness[t] for t in run)
            enforced = target if run_min >= target else run_min - _CARE_EPS_KWH
            if enforced <= 0.0:
                # Only reachable with a target below the tolerance itself, but
                # a negative value would fail the status model and take the
                # solve down over a reporting field. Same guard as below.
                continue
            if intervals < bat.care.hold_steps:
                # debug, not info: while the deadline sits near the horizon end
                # this fires on every rolling solve until the run fits, and
                # enforced_hold_steps on the status topic already reports it.
                logger.debug(
                    "Battery %s: full-charge hold of %d interval(s) cannot be "
                    "sustained from step %d in this horizon; holding for %d.",
                    bat.name,
                    bat.care.hold_steps,
                    start,
                    intervals,
                )
            bat.enforce_care_target(
                ctx, start, enforced, boundaries=len(run), hold_steps=intervals
            )
            continue

        if status != "optimal":
            # The probe stopped early. Its best SOC is a lower bound on what
            # the hardware can do, not a ceiling, so reducing the target to it
            # would silently under-enforce the policy.
            logger.warning(
                "Full-charge probe for battery %s did not prove its limit "
                "within the budget; leaving the target unenforced.",
                bat.name,
            )
            continue

        # Proven out of reach this horizon: hold the model to the best the
        # witness managed. The epsilon keeps a constraint built from a solver
        # reading from being marginally tighter than the reading itself.
        best_step = max(window, key=lambda t: witness[t])
        best_kwh = witness[best_step] - _CARE_EPS_KWH
        if best_kwh <= 0.0:
            continue
        logger.info(
            "Battery %s cannot reach its full-charge target of %.2f kWh in "
            "this horizon; requiring %.2f kWh at step %d instead.",
            bat.name,
            target,
            best_kwh,
            best_step,
        )
        bat.enforce_care_target(ctx, best_step, best_kwh, boundaries=1, hold_steps=0)

    return elapsed


def _add_grid_origin_coupling(ctx: ModelContext, grid: Grid, batteries: list[Battery]) -> None:
    """Bound grid-attributed battery flows by the grid connection.

    A battery's grid-origin pool may only grow with charge that is matched by
    grid import in the same step, and only earn credit for discharge matched
    by grid export in the same step. Summing over all flagged batteries keeps
    one kWh of import from being attributed to two batteries at once; a step
    without import (for example PV-only charging) attributes nothing. Nothing
    is added when no battery has a grid-origin pool.

    Args:
        ctx: The current solve context.
        grid: The grid device, owner of ``import_[t]`` and ``export_[t]``.
        batteries: All battery devices; only those with a pool contribute.
    """
    pooled = [b for b in batteries if b.grid_pool]
    if not pooled:
        return
    for t in ctx.T:
        # Σ grid_in[t] (kW) <= import[t] (kW): charge can only count as grid
        # energy when the grid supplies it in the same step. Summed over the
        # fleet so one kW of import is never attributed to two batteries.
        ctx.solver.add_constraint(sum(b.grid_in[t] for b in pooled) <= grid.import_[t])
        # Σ grid_out[t] (kW) <= export[t] (kW): only discharge that leaves
        # through the meter in the same step earns the credit; summed for the
        # same reason. See IMPLEMENTATION_DETAILS.md §8, subsection "Stored
        # grid energy tax refund".
        ctx.solver.add_constraint(sum(b.grid_out[t] for b in pooled) <= grid.export_[t])


def _dt_from_horizon(horizon: int) -> float:
    """Return the per-step duration in hours (always 0.25 — mimirheim uses 15-minute steps).

    All ``SolveBundle`` arrays are resampled to a 15-minute grid by
    ``ReadinessState.snapshot()`` before reaching this function. The horizon
    is variable in length (1 to any number of steps) but never in resolution.

    The ``horizon`` argument is accepted for API compatibility but not used.

    Args:
        horizon: Total number of steps in the horizon (unused).

    Returns:
        ``0.25`` — the fixed 15-minute step duration in hours.
    """
    return 0.25


def _eval_net_power(ctx: ModelContext, expr: Any) -> float:
    """Evaluate a device's net_power expression after a solve.

    Some devices (PV, StaticLoad) return a plain Python float from
    ``net_power(t)``; others (Battery, EV, Grid) return a solver expression.
    This helper dispatches correctly for both cases.

    A device returning a Python numeric means it has no solver variables — its
    power is determined purely by the forecast. In that case the value is used
    directly without touching the solver.

    Args:
        ctx: The model context providing access to the solver backend.
        expr: The return value of ``device.net_power(t)``.

    Returns:
        The evaluated power in kW (positive = producing, negative = consuming).
    """
    if isinstance(expr, (int, float)):
        return float(expr)
    return ctx.solver.var_value(expr)


def build_and_solve(bundle: SolveBundle, config: MimirheimConfig) -> SolveResult:
    """Build and solve the MILP optimisation model for the current time horizon.

    This is the central function of mimirheim. It takes a validated snapshot of all
    current inputs (prices, forecasts, device states) and the static system
    configuration, constructs a linear programme, solves it, and returns the
    optimal schedule.

    The function is a pure function with no I/O side effects. It does not read
    from MQTT, write files, or log. Callers are responsible for obtaining the
    inputs and acting on the result.

    Steps:
        1. Derive ``horizon`` and ``dt`` from the length of
           ``bundle.horizon_prices``.
        2. Create a fresh ``CBCSolverBackend`` and ``ModelContext``.
        3. Instantiate all device objects from ``config``.
        4. Give every group of two or more batteries or EV chargers a shared
           direction binary, then call ``add_variables(ctx)`` on all devices.
        5. Call ``add_constraints(ctx, inputs)`` on all devices, passing the
           relevant slice of ``bundle`` to each.
        6. Add the power balance constraint for each time step:
           ``sum(d.net_power(t) for d in all_devices) + grid.net_power(t) == 0``.
        7. Call ``ObjectiveBuilder().build(...)`` to set the objective. For
           the ``minimize_consumption`` strategy this also runs a phase-1
           solve internally; ``build`` returns the solver budget that remains.
        8. Call ``ctx.solver.solve()`` with that remaining budget.
        9. If infeasible, return an empty ``SolveResult``.
        10. Extract variable values and assemble ``SolveResult``.

    Args:
        bundle: Validated snapshot of all runtime inputs for this solve cycle.
            Assembled from the latest retained MQTT values by the IO layer.
        config: Validated static system configuration loaded at startup.

    Returns:
        ``SolveResult`` containing the full schedule and solve metadata. If the
        solver finds no feasible solution, ``solve_status`` is ``"infeasible"``
        and ``schedule`` is empty.

    Raises:
        ValueError: If ``bundle`` and ``config`` are internally inconsistent
            (e.g. a device named in ``bundle.battery_inputs`` has no matching
            entry in ``config.batteries``).
    """
    horizon = len(bundle.horizon_prices)
    dt = _dt_from_horizon(horizon)

    solver = CBCSolverBackend(threads=config.solver.threads)
    ctx = ModelContext(solver=solver, horizon=horizon, dt=dt)

    # --- Instantiate all devices ---
    grid = Grid(config=config.grid)

    batteries = [
        Battery(name=name, config=cfg)
        for name, cfg in config.batteries.items()
    ]
    pv_devices = [
        PvDevice(name=name, config=cfg)
        for name, cfg in config.pv_arrays.items()
    ]
    ev_devices = [
        EvDevice(name=name, config=cfg)
        for name, cfg in config.ev_chargers.items()
    ]
    deferrable_loads = [
        DeferrableLoad(name=name, config=cfg)
        for name, cfg in config.deferrable_loads.items()
    ]
    static_loads = [
        StaticLoad(name=name, config=cfg)
        for name, cfg in config.static_loads.items()
    ]
    hybrid_inverters = [
        HybridInverterDevice(name=name, config=cfg)
        for name, cfg in config.hybrid_inverters.items()
    ]
    thermal_boilers = [
        ThermalBoilerDevice(name=name, config=cfg)
        for name, cfg in config.thermal_boilers.items()
    ]
    space_heating_hps = [
        SpaceHeatingDevice(name=name, config=cfg)
        for name, cfg in config.space_heating_hps.items()
    ]
    combi_heat_pumps = [
        CombiHeatPumpDevice(name=name, config=cfg)
        for name, cfg in config.combi_heat_pumps.items()
    ]

    all_devices: list[Any] = [
        *batteries, *pv_devices, *ev_devices, *deferrable_loads, *static_loads,
        *hybrid_inverters, *thermal_boilers, *space_heating_hps, *combi_heat_pumps,
    ]

    # bat_system_mode[t] / ev_shared_mode[t]: shared charge/discharge direction
    # binary, one per step, forcing every battery (or every EV charger) to move
    # the same way. Prevents an anti-roundtrip loss (one device charging while
    # another discharges in the same step). Runs before add_variables so a
    # device handed a shared binary never also creates its own. See
    # IMPLEMENTATION_DETAILS.md §8, subsection "Anti-roundtrip direction binary".
    if len(batteries) >= 2:
        bat_shared_mode = {
            t: ctx.solver.add_var(lb=0.0, ub=1.0, integer=True)
            for t in ctx.T
        }
        for bat in batteries:
            bat.set_external_mode(bat_shared_mode)

    if len(ev_devices) >= 2:
        ev_shared_mode = {
            t: ctx.solver.add_var(lb=0.0, ub=1.0, integer=True)
            for t in ctx.T
        }
        for ev in ev_devices:
            ev.set_external_mode(ev_shared_mode)

    # --- Add variables ---
    grid.add_variables(ctx)
    for device in all_devices:
        device.add_variables(ctx)

    # --- Add constraints ---
    grid.add_constraints(ctx, inputs=None)

    # Starting grid-origin pool per flagged battery, capped at the measured SOC.
    # Computed once here so the solver model and the reported refund
    # (reference rule, computed after the solve) start from the same value.
    grid_origin_pool0: dict[str, float] = {}
    for bat in batteries:
        bat_inputs = bundle.battery_inputs.get(bat.name)
        if bat_inputs is None:
            raise ValueError(
                f"Battery {bat.name!r} appears in config but has no entry in "
                f"bundle.battery_inputs."
            )
        if bat.config.stored_energy_tax_refund and bat_inputs.grid_origin_kwh is None:
            # Readiness always sets a value (0.0 when the measurement is missing),
            # so None means a hand-built or replayed bundle. Assuming an empty
            # pool there would hide the mistake.
            raise ValueError(
                f"Battery {bat.name!r} has stored_energy_tax_refund enabled but "
                f"bundle.battery_inputs[{bat.name!r}].grid_origin_kwh is None. "
                f"Set it explicitly (0.0 for an empty pool)."
            )
        if bat.config.stored_energy_tax_refund:
            grid_origin_pool0[bat.name] = min(
                bat_inputs.grid_origin_kwh or 0.0, bat_inputs.soc_kwh
            )
        # solve_time_utc is what turns the full-charge policy's interval into
        # a horizon step; without it the policy is skipped entirely.
        bat.add_constraints(
            ctx,
            inputs=bat_inputs,
            solve_time_utc=bundle.solve_time_utc,
            grid_origin_pool_kwh=grid_origin_pool0.get(bat.name),
        )

    unknown_pv = set(bundle.pv_forecasts) - set(config.pv_arrays)
    if unknown_pv:
        # A stale key (e.g. an array that was removed from the config after
        # the dump was written) passes the bundle's sum-consistency check,
        # which means its power is counted in the summed pv_forecast, yet it
        # has no device to enter the power balance or the naive-cost baseline
        # below. The solve would quietly run on less PV than the bundle says
        # it carries.
        raise ValueError(
            f"bundle.pv_forecasts contains unknown PV array(s) "
            f"{sorted(unknown_pv)!r}; configured arrays are "
            f"{sorted(config.pv_arrays)!r}."
        )

    # Sum of what the arrays, and the hybrid inverters' own panels, can
    # actually deliver, accumulated below. The naive-cost baseline uses this
    # rather than bundle.pv_forecast so that the comparison is against the
    # same physical limits the optimised plan works under. Crediting the
    # baseline with production clipped away for the devices would understate
    # the savings the optimiser found.
    clipped_pv_kw = [0.0] * horizon

    for pv in pv_devices:
        # Each array gets its own forecast series. Handing every device the
        # summed bundle.pv_forecast would count total PV once per array in
        # the power balance (and publish fleet-total setpoints per device).
        forecast_kw = bundle.pv_forecasts.get(pv.name)
        if forecast_kw is None:
            if len(pv_devices) == 1:
                # Backward compatibility: older dump files carry only the
                # summed series. With a single array the sum IS the array.
                forecast_kw = bundle.pv_forecast
            else:
                raise ValueError(
                    f"PV array {pv.name!r} has no entry in bundle.pv_forecasts. "
                    "Per-array forecasts are required when more than one "
                    "pv_arrays device is configured; the summed pv_forecast "
                    "cannot be attributed to individual arrays."
                )
        # max_deliverable_kw, not max_power_kw: a staged inverter is capped by
        # its highest register, which the schema allows to sit below the
        # configured peak.
        for t, kw in enumerate(clip_forecast(forecast_kw, pv.max_deliverable_kw)):
            if t >= horizon:
                break
            clipped_pv_kw[t] += kw
        pv.add_constraints(
            ctx,
            inputs=PvInputs(forecast_kw=forecast_kw),
        )

    for ev in ev_devices:
        ev_inputs = bundle.ev_inputs.get(ev.name)
        if ev_inputs is None:
            raise ValueError(
                f"EV charger {ev.name!r} appears in config but has no entry in "
                f"bundle.ev_inputs."
            )
        ev.add_constraints(ctx, inputs=ev_inputs, solve_time_utc=bundle.solve_time_utc)

    for dl in deferrable_loads:
        window = bundle.deferrable_windows.get(dl.name)
        start_time = bundle.deferrable_start_times.get(dl.name)
        dl.add_constraints(
            ctx,
            window=window,
            solve_time_utc=bundle.solve_time_utc,
            start_time=start_time,
        )

    unknown_loads = set(bundle.static_load_forecasts) - set(config.static_loads)
    if unknown_loads:
        # A stale key passes the bundle's sum check, so its power is counted
        # in base_load_forecast, yet no device puts it in the power balance.
        raise ValueError(
            f"bundle.static_load_forecasts contains unknown static load(s) "
            f"{sorted(unknown_loads)!r}; configured loads are "
            f"{sorted(config.static_loads)!r}."
        )

    for sl in static_loads:
        # Each load gets its own series. Handing every device the summed
        # base_load_forecast would count the household load once per load.
        load_kw = bundle.static_load_forecasts.get(sl.name)
        if load_kw is None:
            if len(static_loads) == 1:
                # Backward compatibility: older dump files carry only the
                # summed series. With a single load the sum IS the load.
                load_kw = bundle.base_load_forecast
            else:
                raise ValueError(
                    f"Static load {sl.name!r} has no entry in "
                    "bundle.static_load_forecasts. Per-load forecasts are "
                    "required when more than one static_loads device is "
                    "configured; the summed base_load_forecast cannot be "
                    "attributed to individual loads."
                )
        sl.add_constraints(ctx, inputs=StaticLoadInputs(forecast_kw=load_kw))

    for hi in hybrid_inverters:
        hi_inputs = bundle.hybrid_inverter_inputs.get(hi.name)
        if hi_inputs is None:
            raise ValueError(
                f"Hybrid inverter {hi.name!r} appears in config but has no entry in "
                f"bundle.hybrid_inverter_inputs."
            )
        hi.add_constraints(ctx, inputs=hi_inputs)
        # Without storage dispatch a hybrid's panels still feed the house,
        # through its inverter, so the naive baseline counts them too.
        for t, kw in enumerate(clip_forecast(hi_inputs.pv_forecast_kw, hi.config.max_pv_kw)):
            if t >= horizon:
                break
            clipped_pv_kw[t] += kw * hi.config.inverter_efficiency

    for tb in thermal_boilers:
        tb_inputs = bundle.thermal_boiler_inputs.get(tb.name)
        if tb_inputs is None:
            raise ValueError(
                f"Thermal boiler {tb.name!r} appears in config but has no entry in "
                f"bundle.thermal_boiler_inputs."
            )
        tb.add_constraints(ctx, inputs=tb_inputs)

    for sh in space_heating_hps:
        sh_inputs = bundle.space_heating_inputs.get(sh.name)
        if sh_inputs is None:
            raise ValueError(
                f"Space heating HP {sh.name!r} appears in config but has no entry in "
                f"bundle.space_heating_inputs."
            )
        sh.add_constraints(ctx, inputs=sh_inputs)

    for chp in combi_heat_pumps:
        chp_inputs = bundle.combi_hp_inputs.get(chp.name)
        if chp_inputs is None:
            raise ValueError(
                f"Combi heat pump {chp.name!r} appears in config but has no entry in "
                f"bundle.combi_hp_inputs."
            )
        chp.add_constraints(ctx, inputs=chp_inputs)

    # --- Power balance ---
    # At each time step, the sum of all device net_power contributions plus the
    # grid net_power must equal zero. This couples all devices: any surplus
    # production charges batteries or exports; any deficit draws from batteries
    # or imports from the grid.
    for t in ctx.T:
        device_net = sum(d.net_power(t) for d in all_devices)
        grid_net = grid.net_power(t)
        if isinstance(device_net, (int, float)):
            # All devices are forecast-only (no solver variables). The grid
            # must exactly offset the constant device net power.
            ctx.solver.add_constraint(grid_net == -device_net)
        else:
            ctx.solver.add_constraint(device_net + grid_net == 0)

    # --- Grid-origin coupling (stored grid energy tax refund) ---
    # Added before the care probe so the probe solves the complete model.
    _add_grid_origin_coupling(ctx, grid, batteries)

    # --- Full-charge target ---
    # Added here, after every other constraint and before the objective, so
    # the probe below sees the complete model, including the grid hard caps
    # (otherwise its witness could rely on import the final model forbids).
    # add_hard_cap_constraints is idempotent — ObjectiveBuilder.build() also
    # calls it later.
    objective_builder = ObjectiveBuilder()
    objective_builder.add_hard_cap_constraints(ctx, grid, config)

    probe_seconds = _probe_care_targets(ctx, batteries, config)

    # Carried on the result so the publisher can put the floor and the
    # last-full timestamp on a retained topic. That topic is also where the
    # timestamp is read back from after a restart, so this is the persistence
    # path as much as the observability one. Built after the probe because
    # enforced_target_kwh is not known until then, and before the solve because
    # the policy state is true whether or not a schedule comes out.
    battery_care: dict[str, BatteryCareStatus] = {}
    for bat in batteries:
        if bat.care is None:
            continue
        bat_inputs = bundle.battery_inputs[bat.name]
        battery_care[bat.name] = BatteryCareStatus(
            last_full_utc=bat_inputs.last_full_utc,
            # Carried through so the retained payload can restore it: a battery
            # never yet seen full has nothing else to measure its first interval
            # from, and losing the baseline on every restart would keep its
            # first balance charge permanently out of reach.
            care_since_utc=bat_inputs.care_since_utc,
            floor_kwh=bat.care.floor_kwh,
            hours_since_full=bat.care.hours_since_full,
            full_target_kwh=bat.care.full_target_kwh,
            deadline_step=bat.care.deadline_step,
            enforced_target_kwh=(
                bat.care_target[1] if bat.care_target is not None else None
            ),
            enforced_step=(
                bat.care_target[0] if bat.care_target is not None else None
            ),
            hold_steps=bat.care.hold_steps,
            enforced_hold_steps=(
                bat.care_target[2] if bat.care_target is not None else None
            ),
        )

    # --- Objective ---
    # build() returns the solver budget left for the solve below. Most
    # strategies leave the whole of config.solver.time_limit_seconds, but
    # minimize_consumption is lexicographic and spends part of it on its
    # phase-1 solve inside build(). Passing the returned value through is what
    # keeps a two-phase solve inside the configured budget.
    objective_builder = ObjectiveBuilder()
    solve_budget_seconds = objective_builder.build(
        ctx, all_devices, grid, bundle, config
    )
    strategy_degraded = objective_builder.strategy_degraded
    # The probe spent part of the cycle's budget, so the final solve gets what
    # is left rather than the full allowance. Floored just above zero rather
    # than at a whole second, so a cycle configured with a short budget is not
    # silently given several times what it asked for. The floor is still a
    # floor: a time_limit_seconds below 1 ms would overrun it, which is not a
    # configuration worth contorting this arithmetic for.
    solve_budget_seconds = max(1e-3, solve_budget_seconds - probe_seconds)

    # --- Log model size ---
    # Logged at DEBUG so it appears when the operator runs with --log-level DEBUG
    # but does not clutter INFO-level production output.
    # Binary variable count is the key complexity indicator: CBC's
    # branch-and-bound tree has worst-case depth proportional to num_int,
    # while num_cols and num_rows reflect total LP size.
    num_cols, num_rows, num_int, num_nz = ctx.solver.model_stats()
    logger.debug(
        "Model built: %d steps (%.0f h) | %d vars (%d binary) | "
        "%d constraints | %d non-zeros",
        horizon,
        horizon * dt,
        num_cols,
        num_int,
        num_rows,
        num_nz,
    )

    # --- Solve ---
    status = ctx.solver.solve(time_limit_seconds=solve_budget_seconds)

    if status == "infeasible":
        return SolveResult(
            strategy=bundle.strategy,
            strategy_degraded=strategy_degraded,
            solve_time_utc=bundle.solve_time_utc,
            objective_value=0.0,
            solve_status="infeasible",
            schedule=[],
            # The policy state is true whether or not a schedule came out, and
            # it is the only copy of the last-measured-full timestamp. Dropping
            # it here would mean a full charge observed just before an
            # infeasible cycle never reaches the broker, and a restart would
            # re-arm a policy that had just been satisfied.
            battery_care=battery_care,
        )

    obj_val = ctx.solver.objective_value()

    # --- Extract schedule ---
    # For each time step, the solver has chosen setpoints for every device;
    # the code below reads those values into DeviceSetpoint/ScheduleStep
    # objects. Closed-loop device variables (steps the arbitration layer will
    # later mark zero_exchange_active) are deliberately NOT suppressed here —
    # see IMPLEMENTATION_DETAILS.md §9, subsection "Why the solver does not
    # zero out closed-loop device variables".
    schedule: list[ScheduleStep] = []
    for t in ctx.T:
        device_setpoints: dict[str, DeviceSetpoint] = {}

        for bat in batteries:
            device_setpoints[bat.name] = DeviceSetpoint(
                kw=_eval_net_power(ctx, bat.net_power(t)),
                type="battery",
                soc_kwh=ctx.solver.var_value(bat.soc[t]),
            )
        for pv in pv_devices:
            pv_kw = _eval_net_power(ctx, pv.net_power(t))
            caps = pv.config.capabilities
            # power_limit_kw: the production limit setpoint to send to the
            # inverter register. In staged mode this is the chosen stage kW
            # (the register value), not the effective clipped output. The
            # hardware must receive the stage value so it programs the correct
            # power level; the solar resource then determines actual AC output.
            # In continuous power_limit mode this equals the solver's chosen
            # curtailed output. In fixed mode (no capabilities) it is None.
            if pv.config.production_stages is not None:
                power_limit_kw = pv.chosen_stage_kw(t)
            else:
                power_limit_kw = pv_kw if caps.power_limit else None
            # zero_exchange_active: the discrete closed-loop mode register.
            # Initialised to False for devices that have the capability
            # configured, or None for devices that do not. The final per-step
            # value is set later by control_arbitration.assign_control_authority,
            # which runs after this function returns.
            zero_exchange_active = False if caps.zero_export else None
            # on_off_active: True when the solver chose to switch on the array
            # at this step; False when it chose to switch it off. None when the
            # device has no on/off capability configured.
            on_off_active = pv.is_on(t) if caps.on_off else None
            # pv_is_curtailed: True when mimirheim is actively limiting PV output
            # below what the solar resource could deliver. Published for all
            # controllable modes (staged, power_limit, on_off). None for fixed
            # mode arrays, where the forecast is always used as-is.
            is_controllable = (
                pv.config.production_stages is not None
                or caps.power_limit
                or caps.on_off
            )
            pv_is_curtailed = pv.is_curtailed(t) if is_controllable else None
            device_setpoints[pv.name] = DeviceSetpoint(
                kw=pv_kw,
                type="pv",
                power_limit_kw=power_limit_kw,
                zero_exchange_active=zero_exchange_active,
                on_off_active=on_off_active,
                pv_is_curtailed=pv_is_curtailed,
            )
        for ev in ev_devices:
            # zero_exchange_active: initialise to False (not in closed-loop mode)
            # for devices that have the capability register, or None for devices
            # that do not. The final per-step value is set later by
            # control_arbitration.assign_control_authority, based on grid
            # exchange and enforcer selection.
            ev_zea = False if ev.config.capabilities.zero_exchange else None
            # loadbalance_active: initialise to False for loadbalance-capable
            # devices, None otherwise.
            ev_lb = False if ev.config.capabilities.loadbalance else None
            device_setpoints[ev.name] = DeviceSetpoint(
                kw=_eval_net_power(ctx, ev.net_power(t)),
                type="ev_charger",
                zero_exchange_active=ev_zea,
                loadbalance_active=ev_lb,
                soc_kwh=ctx.solver.var_value(ev.soc[t]),
            )
        for dl in deferrable_loads:
            device_setpoints[dl.name] = DeviceSetpoint(
                kw=_eval_net_power(ctx, dl.net_power(t)),
                type="deferrable_load",
            )
        for sl in static_loads:
            device_setpoints[sl.name] = DeviceSetpoint(
                kw=_eval_net_power(ctx, sl.net_power(t)),
                type="static_load",
            )
        for hi in hybrid_inverters:
            hi_cfg = config.hybrid_inverters[hi.name]
            # zero_exchange_active is False (explicitly disabled) when the inverter
            # supports the zero-export/import constraint, and None when the
            # capability is absent (field left unset in the setpoint).
            hi_zea = False if hi_cfg.capabilities.zero_exchange else None
            device_setpoints[hi.name] = DeviceSetpoint(
                kw=_eval_net_power(ctx, hi.net_power(t)),
                type="hybrid_inverter",
                zero_exchange_active=hi_zea,
                soc_kwh=ctx.solver.var_value(hi.soc[t]),
            )
        for tb in thermal_boilers:
            device_setpoints[tb.name] = DeviceSetpoint(
                kw=_eval_net_power(ctx, tb.net_power(t)),
                type="thermal_boiler",
            )
        for sh in space_heating_hps:
            device_setpoints[sh.name] = DeviceSetpoint(
                kw=_eval_net_power(ctx, sh.net_power(t)),
                type="space_heating_hp",
            )
        for chp in combi_heat_pumps:
            device_setpoints[chp.name] = DeviceSetpoint(
                kw=_eval_net_power(ctx, chp.net_power(t)),
                type="combi_heat_pump",
            )

        schedule.append(
            ScheduleStep(
                t=t,
                grid_import_kw=ctx.solver.var_value(grid.import_[t]),
                grid_export_kw=ctx.solver.var_value(grid.export_[t]),
                devices=device_setpoints,
            )
        )

    # Extract the solver-recommended start datetime for each deferrable load
    # that was in binary scheduling state (i.e. dl.start is populated).
    # We scan the completed schedule for the first step where the load's kw is
    # nonzero, then convert the step index to a wall-clock UTC datetime.
    # bundle.solve_time_utc is already the 15-minute slot boundary (floored by
    # ReadinessState.snapshot()), so it is used directly as the step origin.
    _step_td = timedelta(seconds=int(dt * 3600))

    deferrable_recommended_starts: dict[str, datetime] = {}
    for dl in deferrable_loads:
        if not dl.start:
            # Not in scheduling state — running, committed, or no window.
            continue
        for step in schedule:
            kw = step.devices.get(dl.name, DeviceSetpoint(kw=0.0, type="deferrable_load")).kw
            if abs(kw) > 1e-9:
                recommended_dt = bundle.solve_time_utc + _step_td * step.t
                deferrable_recommended_starts[dl.name] = recommended_dt
                break

    # Reported stored grid energy tax refund: the reference rule over the
    # planned flows, starting from the same pool0 the solver model used.
    stored_energy = _stored_energy_accounting(
        ctx, batteries, grid_origin_pool0, schedule, config, dt
    )

    return SolveResult(
        strategy=bundle.strategy,
        strategy_degraded=strategy_degraded,
        # The single time origin for this result. Every consumer that maps a
        # step index to a wall-clock time reads it from here rather than from
        # the clock, so a result published (or re-published after a broker
        # reconnect) minutes or hours later still describes the quarter hour it
        # was actually computed for.
        solve_time_utc=bundle.solve_time_utc,
        objective_value=obj_val,
        solve_status=status,
        naive_cost_eur=_compute_naive_cost(
            bundle,
            horizon,
            dt,
            # With no PV array or hybrid inverter configured there is nothing
            # to clip against, so fall back to whatever the bundle carries.
            pv_forecast_kw=clipped_pv_kw if pv_devices or hybrid_inverters else None,
            flexible_load_kw=_naive_flexible_load_kw(
                bundle, config, schedule, deferrable_recommended_starts, dt
            ),
        ),
        optimised_cost_eur=_compute_optimised_cost(
            bundle,
            schedule,
            dt,
            refund_eur=stored_energy.refund_eur if stored_energy is not None else 0.0,
        ),
        soc_credit_eur=_compute_soc_credit(bundle, schedule, config),
        schedule=schedule,
        deferrable_recommended_starts=deferrable_recommended_starts,
        battery_care=battery_care,
        stored_energy=stored_energy,
    )


def _stored_energy_accounting(
    ctx: ModelContext,
    batteries: list[Battery],
    grid_origin_pool0: dict[str, float],
    schedule: list[ScheduleStep],
    config: MimirheimConfig,
    dt: float,
) -> StoredEnergyAccounting | None:
    """Compute the reported stored grid energy tax refund after the final solve.

    Reads each flagged battery's planned AC charge, AC discharge and SOC from
    the solver and applies the reference rule. The solver's own attribution
    variables are not used, so the reported refund is deterministic for a
    given dispatch. See IMPLEMENTATION_DETAILS §8, subsection "Stored grid
    energy tax refund".

    Args:
        ctx: Model context after the final solve.
        batteries: All battery devices; only those in ``grid_origin_pool0``
            take part.
        grid_origin_pool0: Starting pool per flagged battery, capped at SOC.
        schedule: Extracted schedule providing grid import and export.
        config: Static configuration holding the refund rate.
        dt: Step duration in hours.

    Returns:
        The accounting, or None when no battery is flagged.
    """
    if not grid_origin_pool0:
        return None
    flows: dict[str, BatteryFlows] = {}
    for bat in batteries:
        if bat.name not in grid_origin_pool0:
            continue
        eta_c, eta_d = efficiency_minima(bat.config)
        flows[bat.name] = BatteryFlows(
            pool0_kwh=grid_origin_pool0[bat.name],
            charge_kwh=[_eval_net_power(ctx, bat.charge_ac_kw(t)) * dt for t in ctx.T],
            discharge_kwh=[_eval_net_power(ctx, bat.discharge_ac_kw(t)) * dt for t in ctx.T],
            soc_after_kwh=[ctx.solver.var_value(bat.soc[t]) for t in ctx.T],
            eta_charge_min=eta_c,
            eta_discharge_min=eta_d,
        )
    return reference_accounting(
        config.grid.stored_energy_tax_refund_eur_per_kwh,
        [step.grid_import_kw * dt for step in schedule],
        [step.grid_export_kw * dt for step in schedule],
        flows,
    )


def _compute_naive_cost(
    bundle: SolveBundle,
    horizon: int,
    dt: float,
    pv_forecast_kw: list[float] | None = None,
    flexible_load_kw: list[float] | None = None,
) -> float:
    """Compute the naive baseline cost in EUR over the horizon.

    The naive baseline represents operating without any storage dispatch:
    the household imports whatever PV cannot cover, and exports any PV surplus
    directly to the grid. No battery, EV, or deferrable load optimisation occurs.

    Flexible loads still deliver the same service as in the plan, but timed
    the naive way (see ``_naive_flexible_load_kw``): a charge-only EV charges
    at full power from the first step, a deferrable load starts at the start
    of its window. Without them, every kWh the plan moves to a cheaper hour
    would count against the plan as if the baseline never consumed it.

    The PV series is the one the arrays can actually deliver, clipped to each
    array's ceiling by the caller, so that the baseline and the optimised plan
    are compared under the same physical limits. It includes each hybrid
    inverter's own panels, clipped to ``max_pv_kw`` and taken through the
    inverter: with no storage dispatch they still feed the house.

    Formula for each step t:

        net_kw = base_load[t] + flexible_load[t] - pv[t]

        if net_kw >= 0:
            cost += net_kw * import_price[t] * dt     # shortfall drawn from grid
        else:
            cost += net_kw * export_price[t] * dt     # surplus fed to grid
                                                       # net_kw is negative, so this
                                                       # subtracts (revenue) when
                                                       # export_price > 0, or adds
                                                       # (penalty) when export_price < 0

    The result may be negative when the average export revenue exceeds the
    import cost across the horizon.

    Args:
        bundle: Solve inputs providing forecasts and prices.
        horizon: Number of time steps in the horizon.
        dt: Step duration in hours (always 0.25 for 15-minute steps).
        pv_forecast_kw: PV production per step in kW, already clipped by the
            caller to each array's deliverable ceiling. That is the configured
            peak, or the highest production stage where a staged inverter's
            registers stop below it. A hybrid inverter's panels are clipped to
            ``max_pv_kw`` and then multiplied by ``inverter_efficiency``. When
            None, ``bundle.pv_forecast`` is used as it stands; callers with
            neither a PV array nor a hybrid inverter configured pass None.
        flexible_load_kw: AC power in kW per step drawn by flexible loads run
            the naive way, from ``_naive_flexible_load_kw``. None means no
            flexible load.

    Returns:
        Naive cost in EUR. Negative values indicate net export revenue.
    """
    pv_kw = pv_forecast_kw if pv_forecast_kw is not None else bundle.pv_forecast
    flex_kw = flexible_load_kw if flexible_load_kw is not None else [0.0] * horizon
    total = 0.0
    for t in range(horizon):
        net_kw = bundle.base_load_forecast[t] + flex_kw[t] - pv_kw[t]
        if net_kw >= 0.0:
            # Load exceeds PV: import the shortfall from the grid.
            total += net_kw * bundle.horizon_prices[t] * dt
        else:
            # PV exceeds load: export the surplus to the grid.
            # net_kw is negative; multiplying by export_price and dt gives a
            # negative contribution (revenue) when export_price > 0, or a
            # positive contribution (cost) when export_price < 0.
            total += net_kw * bundle.horizon_export_prices[t] * dt
    return total


def _naive_flexible_load_kw(
    bundle: SolveBundle,
    config: MimirheimConfig,
    schedule: list[ScheduleStep],
    recommended_starts: dict[str, datetime],
    dt: float,
) -> list[float]:
    """Return the AC power per step that flexible loads draw in the naive baseline.

    The baseline must deliver the same service as the plan, or every kWh the
    plan consumes counts against it. Each flexible load therefore takes the
    same energy as in the plan, timed the way it would run without
    mimirheim:

    - A plugged-in charge-only EV charger (no ``discharge_segments``) charges
      at full power, every charge segment at ``power_max_kw``, from the first
      step until the cell holds what the plan's terminal SOC holds. With
      charge derating configured, each step is capped at the derate line
      evaluated at that step's start-of-step SOC. The last step is partial. Charging losses at full power are drawn from the grid
      as well, so the comparison is at equal cell energy.
    - A deferrable load the solver scheduled in this solve (one with a
      recommended start) runs its ``power_profile`` from the first step of its
      window instead of the planned start.
    - A deferrable load that is already running or committed was not
      scheduled by this solve, so the baseline draws exactly what the plan
      draws.

    A V2H EV is left out: it is storage, and ``soc_credit_eur`` values the
    energy it ends with. An unplugged EV has no SOC balance, so its schedule
    SOC carries no meaning and it is left out as well.

    Args:
        bundle: Solve inputs providing initial SOC and availability per EV.
        config: Static configuration providing each charger's segments.
        schedule: Assembled schedule from the solver. Must be non-empty.
        recommended_starts: Solver-chosen start per deferrable load in binary
            scheduling state, keyed by device name.
        dt: Step duration in hours.

    Returns:
        AC power in kW per step, one value per schedule step. Never negative.
    """
    load = [0.0] * len(schedule)

    for name, ev_inputs in bundle.ev_inputs.items():
        if not ev_inputs.available:
            continue
        ev_cfg = config.ev_chargers.get(name)
        terminal_soc = _terminal_soc_kwh(schedule, name)
        if ev_cfg is None or terminal_soc is None or ev_cfg.discharge_segments:
            continue
        needed_kwh = terminal_soc - ev_inputs.soc_kwh
        full_kw = sum(seg.power_max_kw for seg in ev_cfg.charge_segments)
        derate_line = charge_derate_line(ev_cfg)
        soc_kwh = ev_inputs.soc_kwh
        for t in range(len(schedule)):
            # Charge derating caps each step at the ceiling line evaluated at
            # its start-of-step SOC, the same rule the solver applies.
            step_kw = full_kw
            if derate_line is not None:
                step_kw = min(full_kw, max(0.0, derate_line[0] * soc_kwh + derate_line[1]))
            cell_kwh_per_step = max_charge_energy_kwh(ev_cfg, soc_kwh, dt)
            # A remainder this small is solver rounding, not energy to deliver.
            if needed_kwh <= 1e-9 or cell_kwh_per_step <= 0.0:
                break
            share = min(1.0, needed_kwh / cell_kwh_per_step)
            load[t] += step_kw * share
            needed_kwh -= cell_kwh_per_step * share
            soc_kwh += cell_kwh_per_step * share

    deferrable_names = {
        name
        for step in schedule
        for name, sp in step.devices.items()
        if sp.type == "deferrable_load"
    }
    for name in deferrable_names:
        dl_cfg = config.deferrable_loads.get(name)
        window = bundle.deferrable_windows.get(name)
        if name in recommended_starts and dl_cfg is not None and window is not None:
            # Same step rule as DeferrableLoad: the window's earliest moment,
            # floored to a step and never before the first. The plan's own
            # start is at or after it, so the shifted run fits the horizon.
            first = max(0, int((window.earliest - bundle.solve_time_utc).total_seconds() / 3600.0 / dt))
            for i, kw in enumerate(dl_cfg.power_profile):
                if first + i < len(load):
                    load[first + i] += kw
            continue
        for t, step in enumerate(schedule):
            sp = step.devices.get(name)
            if sp is not None:
                # Consumption is negative kw in the schedule.
                load[t] += max(0.0, -sp.kw)

    return load


def _compute_optimised_cost(
    bundle: SolveBundle, schedule: list[ScheduleStep], dt: float, refund_eur: float
) -> float:
    """Compute the raw grid cash flow of the optimised schedule in EUR.

    Returns import cost minus export revenue across the horizon, with no
    adjustment for changes in stored energy. This is the number that appears
    on the electricity bill if storage were to remain frozen at its current
    state. The reported stored grid energy tax refund lowers that bill, so it
    is subtracted; it is 0.0 when the feature is off.

    Use ``soc_credit_eur`` to compare this figure fairly against
    ``naive_cost_eur``: ``effective_cost = optimised_cost_eur - soc_credit_eur``.

    Args:
        bundle: Solve inputs providing prices.
        schedule: Assembled schedule from the solver.
        dt: Step duration in hours (always 0.25 for 15-minute steps).
        refund_eur: Reported stored grid energy tax refund in EUR.

    Returns:
        Raw grid cash flow in EUR, minus the refund.
    """
    cash = sum(
        step.grid_import_kw * bundle.horizon_prices[step.t] * dt
        - step.grid_export_kw * bundle.horizon_export_prices[step.t] * dt
        for step in schedule
    )
    if refund_eur == 0.0:
        # Feature off: return the cash flow untouched, so existing results
        # stay bit-identical.
        return cash
    return cash - refund_eur


def _avg_discharge_efficiency(
    segments: list | None,
    curve: list | None,
) -> float:
    """Return the power-weighted average discharge efficiency for a storage device.

    Used to convert a cell-energy SOC delta into its AC-side value when
    computing ``soc_credit_eur``: each kWh stored in the cell delivers
    ``avg_discharge_eff`` kWh of AC on the way out, which displaces that
    much grid import.

    Args:
        segments: List of ``EfficiencySegment`` from the stacked-segment
            model, or None.
        curve: List of ``EfficiencyBreakpoint`` from the SOS2 model, or None.

    Returns:
        A scalar efficiency in (0, 1]. Returns 1.0 when neither model is
        provided.
    """
    if segments:
        total_kw = sum(s.power_max_kw for s in segments)
        if total_kw == 0.0:
            return sum(s.efficiency for s in segments) / len(segments)
        return sum(s.efficiency * s.power_max_kw for s in segments) / total_kw
    if curve:
        return sum(bp.efficiency for bp in curve) / len(curve)
    return 1.0


def _terminal_soc_kwh(schedule: list[ScheduleStep], name: str) -> float | None:
    """Return a device's cell SOC at the final step of the schedule.

    Args:
        schedule: Assembled schedule from the solver. Must be non-empty.
        name: Device name to look up in the final step.

    Returns:
        The terminal SOC in kWh, or None when the schedule carries no setpoint
        for the device or the setpoint has no ``soc_kwh``. Either way there is
        no SOC change to value.
    """
    last = schedule[-1].devices.get(name)
    return None if last is None else last.soc_kwh


def _compute_soc_credit(
    bundle: SolveBundle,
    schedule: list[ScheduleStep],
    config: MimirheimConfig,
) -> float:
    """Compute the estimated future value of stored energy built up over the horizon.

    When the solver charges storage at cheap prices, the raw grid cash flow
    increases (import cost rises). This credit quantifies what that investment
    is worth: the net SOC increase at end-of-horizon, converted to its AC-side
    equivalent via discharge efficiency, valued at the average import price.

    Formula per storage device:

        delta_kwh = soc_kwh[T-1] - initial_soc_kwh
        soc_credit += avg_import_price * delta_kwh * discharge_eff

    ``delta_kwh`` is measured at the cell, not at the AC terminals, because
    the question the credit answers is how much energy remains available to
    discharge later. Charging losses never reach the cell and so are not
    stored energy; discharge losses mean a cell gives up more than the AC
    figure in order to deliver it. Summing the schedule's AC kW instead
    overstates the credit in both directions. ``discharge_eff`` converts the
    cell figure back to AC, which is what makes the credit comparable with
    ``optimised_cost_eur``.

    A charge-only EV charger (no ``discharge_segments``) is not storage from
    the household's point of view and is left out, as is an unplugged EV.

    For a battery or an EV charger the single discharge efficiency already
    spans the whole cell-to-AC path. A hybrid inverter splits that path into
    a cell-level ``battery_discharge_efficiency`` and a separate
    ``inverter_efficiency``, so its two factors multiply to the equivalent
    figure.

    A positive credit means the horizon ends with more stored energy than it
    started with. Subtract from ``optimised_cost_eur`` for a fair comparison
    against ``naive_cost_eur``.

    Args:
        bundle: Solve inputs providing initial SOC per device and import prices.
        schedule: Assembled schedule from the solver. Must be non-empty;
            infeasible solves return before this is called.
        config: Static system configuration providing efficiency curves.

    Returns:
        Estimated future value of the net SOC change in EUR. May be negative
        when the horizon ends with less stored energy than it started with.
    """
    n = len(schedule)
    avg_import_price = sum(bundle.horizon_prices[t] for t in range(n)) / n

    credit = 0.0

    for name, bat_inputs in bundle.battery_inputs.items():
        bat_cfg = config.batteries.get(name)
        terminal_soc = _terminal_soc_kwh(schedule, name)
        if bat_cfg is None or terminal_soc is None:
            continue
        discharge_eff = _avg_discharge_efficiency(
            bat_cfg.discharge_segments,
            bat_cfg.discharge_efficiency_curve,
        )
        credit += avg_import_price * (terminal_soc - bat_inputs.soc_kwh) * discharge_eff

    for name, ev_inputs in bundle.ev_inputs.items():
        # An unplugged EV gets no SOC balance constraint, so soc[t] is a free
        # variable that reads as its lower bound rather than the vehicle's real
        # SOC. Valuing that against the real initial SOC would debit the whole
        # pack as though it had been emptied.
        if not ev_inputs.available:
            continue
        ev_cfg = config.ev_chargers.get(name)
        terminal_soc = _terminal_soc_kwh(schedule, name)
        if ev_cfg is None or terminal_soc is None:
            continue
        # A charge-only EV (no V2H) can never return energy to the house, so
        # what it charges is consumption, like a deferrable load, not storage.
        if not ev_cfg.discharge_segments:
            continue
        discharge_eff = _avg_discharge_efficiency(
            ev_cfg.discharge_segments,
            None,  # EvConfig uses only the segments model; no SOS2 curve
        )
        credit += avg_import_price * (terminal_soc - ev_inputs.soc_kwh) * discharge_eff

    for name, hi_inputs in bundle.hybrid_inverter_inputs.items():
        hi_cfg = config.hybrid_inverters.get(name)
        terminal_soc = _terminal_soc_kwh(schedule, name)
        if hi_cfg is None or terminal_soc is None:
            continue
        credit += (
            avg_import_price
            * (terminal_soc - hi_inputs.soc_kwh)
            * hi_cfg.battery_discharge_efficiency
            * hi_cfg.inverter_efficiency
        )

    return credit


def _round4(v: float) -> float:
    """Round a float to 4 decimal places and clamp sub-micro values to zero.

    Solver outputs routinely contain floating-point residuals such as
    -1.3e-12 that represent exact zero in physical terms. Any value whose
    absolute magnitude is smaller than 1e-6 (0.001 W, well below instrument
    noise) is clamped to 0.0. The remaining values are rounded to 4 decimal
    places, giving 0.1 W resolution (0.0001 kW).

    Args:
        v: The raw float from the solver.

    Returns:
        A rounded, noise-free float suitable for human-readable output.
    """
    if abs(v) < 1e-6:
        return 0.0
    return round(v, 4)


def _round_floats(value: Any, rounder: Callable[[float], float]) -> Any:
    """Apply ``rounder`` to every float in a nested JSON-compatible structure.

    Used to round a ``model_dump`` result without naming its fields, so that
    the dump stays derived from the model. Dicts and lists are walked
    recursively; every other type is returned unchanged. Booleans are safe
    because ``bool`` is a subclass of ``int``, not ``float``.

    Args:
        value: A structure of dicts, lists and scalars, as produced by
            ``model_dump(mode="json")``.
        rounder: Applied to each float. Callers pass ``_round4`` for powers and
            energies, or a 6-decimal rounder for prices and costs.

    Returns:
        A new structure with the same shape and every float rounded.
    """
    if isinstance(value, float):
        return rounder(value)
    if isinstance(value, dict):
        return {k: _round_floats(v, rounder) for k, v in value.items()}
    if isinstance(value, list):
        return [_round_floats(v, rounder) for v in value]
    return value


def _config_dump_exclude(config: MimirheimConfig) -> dict[str, Any]:
    """Return the ``exclude`` argument for the config section of the input dump.

    The mqtt section is always excluded: it may contain credentials. The
    stored grid energy tax refund fields are excluded while they hold their
    disabled defaults, so the dump of a configuration that does not use the
    feature is identical to the dump before the feature existed.

    Args:
        config: Static configuration being dumped.

    Returns:
        A nested exclude mapping for ``model_dump``.
    """
    exclude: dict[str, Any] = {"mqtt": True}
    if config.grid.stored_energy_tax_refund_eur_per_kwh == 0.0:
        exclude["grid"] = {"stored_energy_tax_refund_eur_per_kwh": True}
    unflagged = {
        name: {"stored_energy_tax_refund": True}
        for name, bat in config.batteries.items()
        if not bat.stored_energy_tax_refund
    }
    if unflagged:
        exclude["batteries"] = unflagged
    return exclude


def debug_dump(
    bundle: SolveBundle,
    result: SolveResult,
    config: MimirheimConfig,
    dump_dir: Path | None,
    max_dumps: int,
) -> tuple[Path, Path] | None:
    """Write a debug dump of the solve inputs and outputs, if configured.

    This function is called by the solve loop in ``__main__`` after
    ``build_and_solve`` returns. It is **not** called from inside
    ``build_and_solve`` itself — doing so would break the purity guarantee.

    Files are only written when ``dump_dir`` is not None. The caller
    (``__main__``) is responsible for only calling this function when debug
    mode is enabled — ``config.debug.enabled`` controls both the log level
    and whether dumps are produced.

    The input file contains all bundle fields plus a top-level ``config`` key
    holding the static configuration with the ``mqtt`` section omitted.
    The ``mqtt`` section is excluded because it may contain credentials
    (``username``, ``password``) and connection details that have no analytical
    value. The config is embedded so that analysis tools (``analyse_dump.py``)
    have access to device parameters such as ``capacity_kwh`` and
    ``min_soc_kwh`` without requiring a separate config file.

    The output file is a post-processed version of ``SolveResult`` with:

    - Null device fields (``power_limit_kw``, ``zero_exchange_active``, ``loadbalance_active``) omitted.
    - Per-step import and export prices added (from the corresponding bundle
      horizon arrays), so the output file is self-contained for analysis.
    - All float values rounded to 4 decimal places (0.1 W resolution).
    - Sub-1e-6 solver residuals (e.g. ``-1.3e-12``) clamped to 0.0.
    - Step index ``t`` replaced by the UTC datetime string for that step.

    These transformations are applied only to the dump file. The live
    ``SolveResult`` object passed to the MQTT publisher is not modified.

    Args:
        bundle: The solve inputs; written as ``<ts>_input.json``.
        result: The solve outputs; written as ``<ts>_output.json``.
        config: The static mimirheim configuration. The ``mqtt`` section is
            excluded from the dump to avoid writing credentials to disk.
        dump_dir: Directory to write dumps into. None disables all dumping.
        max_dumps: Maximum number of dump pairs to retain. Older files are
            deleted when the limit is exceeded. 0 means unlimited.

    Returns:
        A tuple ``(input_path, output_path)`` for the files written, or
        ``None`` if ``dump_dir`` is ``None`` and no files were written.
    """
    if dump_dir is None:
        return None

    dump_dir.mkdir(parents=True, exist_ok=True)
    # Use the moment the trigger was received (bundle.triggered_at_utc) as the
    # filename timestamp. This is the wall-clock time the solve was initiated,
    # not the post-solve write time. Two solves in the same 15-minute slot
    # therefore get distinct filenames. Falls back to datetime.now() only when
    # triggered_at_utc is absent (e.g. test bundles).
    ts = (bundle.triggered_at_utc or datetime.now(timezone.utc)).strftime(
        "%Y-%m-%dT%H-%M-%SZ"
    )

    # Input file: bundle fields at top level, config embedded under "config".
    # The mqtt section is excluded: it may contain credentials and is not
    # needed for post-hoc analysis.
    input_dict = json.loads(bundle.model_dump_json(exclude_none=True))
    input_dict["config"] = config.model_dump(
        exclude=_config_dump_exclude(config), exclude_none=True
    )
    (dump_dir / f"{ts}_input.json").write_text(
        json.dumps(input_dict, indent=2, default=str)
    )

    # Output file: post-processed for human readability.
    # bundle.solve_time_utc is the 15-minute slot boundary (floored by
    # ReadinessState.snapshot()), so step datetimes are derived directly from it.
    step_seconds = 15 * 60

    steps = []
    for step in result.schedule:
        t_dt = bundle.solve_time_utc + timedelta(seconds=step.t * step_seconds)

        # Every field on the model reaches the dump, because the dump is
        # derived from the model rather than from a hand-written list of
        # fields to copy. A list has to be edited whenever the model gains a
        # field, and nothing fails when it is not: soc_kwh was added to
        # DeviceSetpoint and consumed by the reporter while this writer went on
        # omitting it, and the reporter's fallback turned the absent key into a
        # flat zero SOC chart rather than an error.
        #
        # exclude_none drops fields the device does not have, so a battery does
        # not gain a null power_limit_kw. That keeps "no such capability"
        # distinguishable from a real value, which several reporter code paths
        # rely on.
        #
        # If a field ever needs keeping out of the dump, pass it to exclude=
        # here, as the config dump above does for the credential-bearing mqtt
        # section. Prefer Field(exclude=True) on the model when the field
        # should not be published anywhere: these models are serialised whole
        # onto MQTT as well, so excluding only here would let the two
        # representations disagree, which is how the soc_kwh gap survived so
        # long.
        step_dict: dict = {
            "t": t_dt.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "import_price_eur_per_kwh": round(bundle.horizon_prices[step.t], 6),
            "export_price_eur_per_kwh": round(bundle.horizon_export_prices[step.t], 6),
        }
        step_dict.update(
            _round_floats(
                step.model_dump(mode="json", exclude_none=True, exclude={"devices", "t"}),
                _round4,
            )
        )
        step_dict["devices"] = {
            name: _round_floats(
                sp.model_dump(mode="json", exclude_none=True), _round4
            )
            for name, sp in step.devices.items()
        }
        steps.append(step_dict)

    # Costs and the objective keep 6 decimals; powers and energies are rounded
    # by _round4, which also clamps solver noise below 1e-6 to zero.
    out_dict = _round_floats(
        result.model_dump(mode="json", exclude_none=True, exclude={"schedule"}),
        lambda v: round(v, 6),
    )
    out_dict["schedule"] = steps

    (dump_dir / f"{ts}_output.json").write_text(
        json.dumps(out_dict, indent=2)
    )

    _rotate_dumps(dump_dir, max_dumps)
    logger.debug("Solve dump written to %s/%s_*.json", dump_dir, ts)
    return (dump_dir / f"{ts}_input.json", dump_dir / f"{ts}_output.json")


def _rotate_dumps(dump_dir: Path, max_dumps: int) -> None:
    """Delete the oldest dump file pairs if the pair count exceeds max_dumps.

    Each solve produces two files (``*_input.json`` and ``*_output.json``).
    ``max_dumps`` is the maximum number of *pairs* to retain. Files are grouped
    by the timestamp prefix that precedes ``_input`` or ``_output``, so a pair
    is always deleted together.

    Args:
        dump_dir: Directory containing dump files.
        max_dumps: Maximum number of pairs to retain. 0 means unlimited.
    """
    if max_dumps <= 0:
        return
    # Collect unique timestamp prefixes, sorted oldest first.
    prefixes: list[str] = []
    seen: set[str] = set()
    for f in sorted(dump_dir.glob("*.json")):
        for suffix in ("_input.json", "_output.json"):
            if f.name.endswith(suffix):
                prefix = f.name[: -len(suffix)]
                if prefix not in seen:
                    seen.add(prefix)
                    prefixes.append(prefix)
                break
    for old_prefix in prefixes[:-max_dumps]:
        for suffix in ("_input.json", "_output.json"):
            (dump_dir / f"{old_prefix}{suffix}").unlink(missing_ok=True)
