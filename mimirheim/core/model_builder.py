"""model_builder — assembles and solves the MILP for one mimirheim cycle.

This module is the entry point for the solver pipeline. The single public
function ``build_and_solve`` takes a ``SolveBundle`` (runtime inputs) and a
``MimirheimConfig`` (static configuration), constructs the full MILP model, solves
it, and returns a ``SolveResult``.

The result of ``build_and_solve`` depends only on its arguments. It does not
write files, publish to MQTT, change its inputs, or keep state between calls;
callers are responsible for those actions. It may log, but logging must never
affect the result. It reads the clock only for the solver's time budget.

The ``debug_dump`` helper is also defined here but is called by the solve loop
in ``__main__``, not inside ``build_and_solve``.

This module imports from ``mimirheim.core``, ``mimirheim.config``, and ``mimirheim.devices``
but never from ``mimirheim.io``.
"""

import json
import logging
import time
from collections.abc import Callable, Sequence
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from mimirheim.config.schema import MimirheimConfig
from mimirheim.core.bundle import BatteryCareStatus, ScheduleStep, SolveBundle, SolveResult
from mimirheim.core.context import ModelContext
from mimirheim.core.objective import ObjectiveBuilder
from mimirheim.core.recovery import settle_shortfalls
from mimirheim.core.solver_backend import HighsSolverBackend
from mimirheim.core.steps import STEP, STEP_HOURS
from mimirheim.devices.contract import (
    ChargesFully,
    ChoosesStart,
    Device,
    SharesDirection,
    SuggestsStart,
)
from mimirheim.devices.grid import Grid
from mimirheim.devices.registry import DEVICE_CLASSES

logger = logging.getLogger("mimirheim.solver")

# How far, in kWh, a charge that was read from the solver may lie above what is
# possible. The solver keeps each constraint only to about 1e-6, and the charge adds
# up the errors of all steps. See ADR 0011, "The margin for rounding".
_CARE_SLACK_KWH = 5e-5

# Share of the time budget for finding the fastest recovery. Only a cycle in
# which a device starts outside its range, or has too high a demand, uses it.
_RECOVERY_SHARE = 0.1

# The same for the check that follows when that solve, or the one for a limit that
# cannot be kept, runs out of time. On the benchmark cold_combi_tank_winter_48h it
# needs 1.5 to 2.5 of 3.9 seconds. See ADR 0013, "A recovery that is not finished".
_RECHECK_SHARE = 0.1

# Share of the time limit that the first attempt leaves for the second one, for when
# it finds no plan and no proof that there is none. See ADR 0013, "When the time
# runs out", for the measurements behind it.
_SECOND_ATTEMPT_SHARE = 1.0 / 3.0

# The same as _RECOVERY_SHARE for a cycle in which a limit cannot be kept. That solve
# looks for the exact optimum, so it gets more. The full charge can take a third after
# it, and minimize_consumption needs half for its last solve.
_SHORTFALL_SHARE = 0.25

# The same when the first attempt gave no proof. That solve begins with a simple plan
# and is usually done in a second, but on a slow computer a quarter is too short for
# that second. See ADR 0013, "A start for the solver".
_SHORTFALL_SHARE_WITH_START = 0.4


def _probe_care_targets(
    ctx: ModelContext,
    stores: Sequence[ChargesFully],
    budget: float,
) -> float:
    """Pin each due full-charge target to a step the model can actually reach.

    Solves the model once with a purely feasibility-driven objective (minimise
    the total SOC gap between each due store and its own target) to obtain a
    witness trajectory, then pins each store's target to a step and hold
    length that witness already achieved. This guarantees the policy can never
    make the real solve infeasible, at the cost of occasionally under-enforcing
    a target that was in fact reachable (a bounded, self-correcting loss —
    retried next cycle).

    See README.md's "Periodic full charge (`soc_ratchet`)" section for the
    user-facing policy behaviour, and ADR 0011, "Details of the extra solve",
    for why this asks the solver instead of computing reachability directly and
    why the objective sums per-battery gaps rather than total stored energy.

    Args:
        ctx: The solve context, with every constraint already added —
            including the grid hard caps, which are normally added by
            ``ObjectiveBuilder`` and must be in place before this runs.
        stores: All devices in the model that can have a full-charge policy.
        budget: Time budget for this solve, in seconds. At most a third of the
            cycle, so the two-phase minimize_consumption strategy still has a
            workable half left after this.

    Returns:
        Seconds of the cycle's solver budget consumed. Zero when no store had
        a target due, in which case no probe was run and the model is untouched.
    """
    due = [
        (store, store.care.deadline_step, store.care.full_target_kwh, store.care.hold_steps)
        for store in stores
        if store.care is not None
        and store.care.deadline_step is not None
        and store.care.full_target_kwh is not None
    ]
    if not due:
        return 0.0

    # The probe carries no prices, so it normally finishes far inside its budget.
    started = time.monotonic()

    gap_sum: Any = None
    for store, deadline_step, target, _ in due:
        for t in ctx.T:
            if t < deadline_step:
                continue
            # gap: kWh that the store is short of its target at the end of step t.
            gap = ctx.solver.add_var(lb=0.0, ub=store.config.capacity_kwh)
            ctx.solver.add_constraint(gap >= target - store.soc[t])
            gap_sum = gap if gap_sum is None else gap_sum + gap

    if gap_sum is None:
        return time.monotonic() - started

    ctx.solver.set_objective_minimize(gap_sum)
    status = ctx.solver.solve(time_limit_seconds=budget)
    elapsed = time.monotonic() - started

    if status == "infeasible":
        # No witness, so nothing is imposed. Either the model is already
        # unsatisfiable for reasons unrelated to this policy, in which case the
        # caller's solve will report that, or the probe ran out of time, which
        # says nothing about what is reachable.
        proved = ctx.solver.last_status_proved_infeasible
        logger.log(
            # A second attempt may still give a schedule, with its own warning.
            logging.INFO if proved else logging.WARNING,
            "Full-charge probe produced no trajectory (%s); leaving the target "
            "unenforced for %s.",
            "model is infeasible" if proved else "no solution within the probe budget",
            ", ".join(store.name for store, *_ in due),
        )
        return elapsed

    for store, deadline_step, target, asked_hold_steps in due:
        window = [t for t in ctx.T if t >= deadline_step]
        witness = {t: ctx.solver.var_value(store.soc[t]) for t in window}

        # Tolerance on the way in. The enforced value is then never more than
        # the witness has, and the constraint asks _CARE_SLACK_KWH less than that, so
        # it never asks for more than is possible. That is the one guarantee
        # this function exists to provide.
        reached = [t for t in window if witness[t] >= target - _CARE_SLACK_KWH]
        if reached:
            start = reached[0]
            # soc[t] is measured at step boundaries, so a hold of H intervals
            # needs H + 1 consecutive boundaries at the target (one extra
            # unless the store arrived already full). See README.md's
            # "Periodic full charge (soc_ratchet)" section for the full
            # boundaries-vs-intervals reasoning.
            arrived_full = (
                start == 0
                and store.initial_soc_kwh is not None
                and store.initial_soc_kwh >= target - _CARE_SLACK_KWH
            )
            want = max(1, asked_hold_steps + (0 if arrived_full else 1))
            run = [start]
            for t in range(start + 1, start + want):
                if t not in witness or witness[t] < target - _CARE_SLACK_KWH:
                    break
                run.append(t)
            # Capped at what was asked: a store that arrived full with a
            # hold of 0 still has soc[0] pinned, which is one interval held,
            # but it was asked for a touch and a touch reports 0.
            intervals = min(asked_hold_steps, len(run) - (0 if arrived_full else 1))
            # Not below 0, which the status model rejects.
            enforced = max(0.0, min(target, *(witness[t] for t in run)))
            if intervals < asked_hold_steps:
                # debug, not info: while the deadline sits near the horizon end
                # this fires on every rolling solve until the run fits, and
                # enforced_hold_steps on the status topic already reports it.
                logger.debug(
                    "Battery %s: full-charge hold of %d interval(s) cannot be "
                    "sustained from step %d in this horizon; holding for %d.",
                    store.name,
                    asked_hold_steps,
                    start,
                    intervals,
                )
            store.enforce_care_target(
                ctx, start, enforced, _CARE_SLACK_KWH, boundaries=len(run), hold_steps=intervals
            )
            continue

        if status != "optimal":
            # The probe stopped early. Its best SOC is a lower bound on what
            # the hardware can do, not a ceiling, so reducing the target to it
            # would silently under-enforce the policy.
            logger.warning(
                "Full-charge probe for battery %s did not prove its limit "
                "within the budget; leaving the target unenforced.",
                store.name,
            )
            continue

        # Proven out of reach this horizon: hold the model to the best the
        # witness managed.
        best_step = max(window, key=lambda t: witness[t])
        # A best charge of 0 is reported as well: an empty target would say
        # that the solver ran out of time.
        best_kwh = witness[best_step] if witness[best_step] > _CARE_SLACK_KWH else 0.0
        logger.info(
            "Battery %s cannot reach its full-charge target of %.2f kWh in "
            "this horizon; requiring %.2f kWh at step %d instead.",
            store.name,
            target,
            best_kwh,
            best_step,
        )
        store.enforce_care_target(ctx, best_step, best_kwh, _CARE_SLACK_KWH)

    return elapsed


def _eval_net_power(ctx: ModelContext, expr: Any) -> float:
    """Evaluate a device's net_power expression after a solve.

    Some devices, such as those that follow a forecast, return a plain Python
    float from ``net_power(t)``; others return a solver expression.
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


def create_devices(config: MimirheimConfig) -> list[Device]:
    """Create a device for each entry in the device sections of the configuration.

    Devices hold the solver variables of one solve, so each solve needs new ones.
    What runs after the solve also creates its own, and may only call the members
    that work without a solve; see ``mimirheim.devices.contract``.

    Args:
        config: Validated static system configuration.

    Returns:
        The devices in the order of ``DEVICE_CLASSES``. That is also the order of
        their variables and constraints in the model.
    """
    return [
        device_class(name, device_config)
        for section, device_class in DEVICE_CLASSES.items()
        for name, device_config in getattr(config, section).items()
    ]


def build_and_solve(bundle: SolveBundle, config: MimirheimConfig) -> SolveResult:
    """Build and solve the MILP optimisation model for the current time horizon.

    This is the central function of mimirheim. It takes a validated snapshot of all
    current inputs (prices, forecasts, device states) and the static system
    configuration, constructs a linear programme, solves it, and returns the
    optimal schedule.

    When a limit that a user sets cannot be kept, such as a comfort band in
    severe frost, the first attempt finds no schedule. A second one then lets
    those limits give way, by as little as possible. The limits on grid power give
    way only for devices whose power is no decision, such as loads. The first
    attempt has only hard limits, so a limit that can be kept is kept at any
    price. Part of the time limit is kept for the second attempt. When the first
    runs out of time without a plan, a limit that could be kept may therefore be
    missed. See ADR 0013, "A limit that cannot be kept" and "When the time runs
    out".

    The function does not read from MQTT, write files, or change its inputs.
    Callers are responsible for obtaining the inputs and acting on the result.
    Logging is allowed here, but must never affect the result. The clock may
    only be read for the solver's time budget.

    Steps of an attempt:
        1. Derive ``horizon`` from the length of ``bundle.horizon_prices``. A
           step is always 15 minutes.
        2. Create a fresh solver backend and ``ModelContext``.
        3. Create a device for each entry in the device sections of ``config``,
           and check that ``bundle`` has their inputs.
        4. Give every group of two or more devices of one type that share a
           direction the same direction binary, then call
           ``add_variables(ctx)`` on all devices.
        5. Call ``add_constraints_from(ctx, bundle)`` on all devices. Each takes
           its own inputs from ``bundle``.
        6. Add the power balance constraint for each time step:
           ``sum(d.net_power(t) for d in all_devices) + grid.net_power(t) == 0``.
        7. If a device starts outside its range, or has a heat demand that is
           out of reach, solve once for the fastest recovery and require it.
           When that runs out of time, solve once more, to see which devices can
           still do their best. When the second attempt finds nothing and proves
           nothing, try this step once more with more time.
        8. Call ``ObjectiveBuilder().build(...)`` to set the objective. For
           the ``minimize_consumption`` strategy this also runs a phase-1
           solve internally; ``build`` returns the solver budget that remains.
        9. Call ``ctx.solver.solve()`` with that remaining budget.
        10. If that finds nothing but phase 1 did, use the plan of phase 1.
            If there is no plan at all, return an empty ``SolveResult``.
        11. Extract variable values and assemble ``SolveResult``.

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
    limit = config.solver.time_limit_seconds
    started = time.monotonic()
    first_config = _with_time_limit(config, limit * (1.0 - _SECOND_ATTEMPT_SHARE))
    result, proved = _attempt(bundle, first_config, limits_may_give=False)
    # What the first attempt did not use is for the second one as well.
    left = limit - (time.monotonic() - started)
    if result.solve_status != "infeasible":
        return result
    if left <= 0.0:
        return result
    second, _ = _attempt(
        bundle,
        _with_time_limit(config, left),
        limits_may_give=True,
        must_give=proved,
        fixed_power=_fixed_powers(bundle, config),
    )
    return second


def _with_time_limit(config: MimirheimConfig, seconds: float) -> MimirheimConfig:
    """Return the configuration with another time limit for the solver."""
    solver = config.solver.model_copy(update={"time_limit_seconds": seconds})
    return config.model_copy(update={"solver": solver})


def _fixed_powers(bundle: SolveBundle, config: MimirheimConfig) -> list[dict[str, float]]:
    """Return the power of each device that has no choice, in kW per step.

    These are loads, panels that cannot be limited, and appliances with a published
    start. All other devices can stay off or miss their limits.

    Args:
        bundle: The inputs of ``build_and_solve``.
        config: Its configuration.
    """
    # The model is never solved. It is there because a device knows its power only
    # after it has taken its inputs. limits_may_give: the first attempt has logged
    # what the devices have to say about them.
    ctx = ModelContext(
        solver=HighsSolverBackend(threads=config.solver.threads),
        horizon=len(bundle.horizon_prices),
        dt=STEP_HOURS,
        limits_may_give=True,
    )
    devices = create_devices(config)
    for device in devices:
        device.add_variables(ctx)
        device.add_constraints_from(ctx, bundle)
    powers = [{device.name: device.net_power(t) for device in devices} for t in ctx.T]
    # A number is a power that is no decision. An expression is one that is.
    return [
        {name: float(kw) for name, kw in step.items() if isinstance(kw, (int, float))}
        for step in powers
    ]


def _attempt(
    bundle: SolveBundle,
    config: MimirheimConfig,
    *,
    limits_may_give: bool,
    must_give: bool = True,
    fixed_power: Sequence[dict[str, float]] = (),
) -> tuple[SolveResult, bool]:
    """Build the model and solve it once, see ``build_and_solve``.

    Args:
        bundle: The inputs of ``build_and_solve``.
        config: The configuration, with the time that this attempt may take.
        limits_may_give: Whether the comfort band, the lowest temperature of a
            tank, the heat demand, the departure target and the window of an
            appliance may be missed, by as little as possible.
        must_give: Whether the first attempt proved that not every limit can be
            kept. Only for the text of the warnings.
        fixed_power: What ``_fixed_powers`` returns, if the limits on grid power
            may be exceeded for those devices.

    Returns:
        The result, and whether an infeasible one is proven to be so.
    """
    horizon = len(bundle.horizon_prices)
    dt = STEP_HOURS

    solver = HighsSolverBackend(threads=config.solver.threads)
    ctx = ModelContext(solver=solver, horizon=horizon, dt=dt, limits_may_give=limits_may_give)

    # --- Instantiate all devices ---
    grid = Grid(config=config.grid, fixed_power=fixed_power)

    for section, device_class in DEVICE_CLASSES.items():
        device_class.check_inputs(bundle, getattr(config, section))
    all_devices = create_devices(config)

    # shared_mode[t]: direction of all devices of one type in step t, 1 for
    # charging and 0 for discharging. It prevents the loss of one device
    # charging while another discharges. Runs before add_variables, so that a
    # device given a shared binary does not also create its own. See ADR 0004,
    # "A shared direction".
    for device_class in DEVICE_CLASSES.values():
        sharing = [
            device
            for device in all_devices
            if type(device) is device_class and isinstance(device, SharesDirection)
        ]
        if len(sharing) < 2:
            continue
        shared_mode = {t: ctx.solver.add_var(lb=0.0, ub=1.0, integer=True) for t in ctx.T}
        for sharer in sharing:
            sharer.set_external_mode(shared_mode)

    # --- Add variables ---
    grid.add_variables(ctx)
    for device in all_devices:
        device.add_variables(ctx)

    # --- Add constraints ---
    grid.add_constraints(ctx, inputs=None)

    for device in all_devices:
        device.add_constraints_from(ctx, bundle)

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

    # --- Full-charge target ---
    # Added here, after every other constraint and before the objective, so
    # the probe below sees the complete model, including the grid hard caps
    # (otherwise its witness could rely on import the final model forbids).
    # build() adds the caps too, unless the same builder has already done so.
    objective_builder = ObjectiveBuilder()
    objective_builder.add_hard_cap_constraints(ctx, grid, config)

    # Devices that start outside their range, or are asked for too much heat,
    # get as close as the household allows. This comes before the full-charge
    # target, which must fit the schedules that are left.
    share = _RECOVERY_SHARE
    if limits_may_give:
        share = _SHORTFALL_SHARE if must_give else _SHORTFALL_SHARE_WITH_START
    recovery_budget = config.solver.time_limit_seconds * share
    # At most half of what the solve before leaves minimize_consumption for its last
    # solve, which has to fit in the same half of the time.
    recheck_share = min(_RECHECK_SHARE, (0.5 - share) / 2.0)
    recheck_budget = config.solver.time_limit_seconds * recheck_share
    started = time.monotonic()
    if limits_may_give:
        # A proof that not every limit can be kept says nothing about how hard it is to
        # find a plan that misses them. With a start the solver has one at once, and each
        # later solve goes on from the solution before it.
        solver.suggest_start(_simple_start(ctx, grid, all_devices, bundle, config))
    settled = settle_shortfalls(
        ctx,
        recovery_budget,
        solve_time_utc=bundle.solve_time_utc,
        must_give=must_give,
        recheck_seconds=recheck_budget,
    )
    most_seconds = recovery_budget + recheck_budget
    care_budget = config.solver.time_limit_seconds / 3.0
    if limits_may_give and settled == "infeasible" and not solver.last_status_proved_infeasible:
        # Nothing was found in this small share of the time, which is no proof that there is
        # nothing. So look once more, also in the time that a full charge could have had: no
        # schedule at all is worse than a full charge that is not enforced.
        most_seconds = recovery_budget + care_budget
        settled = settle_shortfalls(
            ctx,
            max(0.0, most_seconds - (time.monotonic() - started)),
            solve_time_utc=bundle.solve_time_utc,
            must_give=must_give,
            recheck_seconds=0.0,
        )
    # A solver can take longer than it may. That must not use up the time for the
    # schedule itself.
    may_miss = bool(ctx.shortfalls or ctx.overruns or ctx.excesses)
    probe_seconds = min(time.monotonic() - started, most_seconds) if may_miss else 0.0
    # What was used above recovery_budget. The full-charge target gives up that time, so a
    # cycle that needs every solve does not become longer.
    care_budget -= max(0.0, probe_seconds - recovery_budget)

    fully_charging = [device for device in all_devices if isinstance(device, ChargesFully)]
    # Whether to give up. The second attempt has no use without a limit that can
    # give way, or without a plan that shows by how much. The first one always
    # goes on: a solver can claim a proof that is wrong, see ADR 0001.
    hopeless = limits_may_give and (not may_miss or settled == "infeasible")
    if not hopeless:
        probe_seconds += _probe_care_targets(ctx, fully_charging, max(0.0, care_budget))

    # Carried on the result so the publisher can put the floor and the
    # last-full timestamp on a retained topic. That topic is also where the
    # timestamp is read back from after a restart, so this is the persistence
    # path as much as the observability one. Built after the probe because
    # enforced_target_kwh is not known until then, and before the solve because
    # the policy state is true whether or not a schedule comes out.
    battery_care: dict[str, BatteryCareStatus] = {}
    for store in fully_charging:
        care_status = store.care_status()
        if care_status is not None:
            battery_care[store.name] = care_status

    if hopeless:
        return _no_schedule(bundle, battery_care), solver.last_status_proved_infeasible

    # --- Objective ---
    # build() returns the solver budget left for the solve below. Most
    # strategies leave the whole of config.solver.time_limit_seconds, but
    # minimize_consumption is lexicographic and spends part of it on its
    # phase-1 solve inside build(). Passing the returned value through is what
    # keeps a two-phase solve inside the configured budget.
    solve_budget_seconds = objective_builder.build(
        ctx, all_devices, grid, bundle, config
    )
    strategy_degraded = objective_builder.strategy_degraded
    # The probe spent part of the cycle's budget, so the final solve gets what
    # is left rather than the full allowance. Floored just above zero rather
    # than at a whole second, so a cycle configured with a short budget is not
    # silently given several times what it asked for. The floor is still a
    # floor: a time_limit_seconds of some milliseconds would overrun it, which is not a
    # configuration worth contorting this arithmetic for.
    solve_budget_seconds = max(1e-3, solve_budget_seconds - probe_seconds)

    # --- Log model size ---
    # Logged at DEBUG so it appears when the operator runs with --log-level DEBUG
    # but does not clutter INFO-level production output.
    # Binary variable count is the key complexity indicator: the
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

    if status == "infeasible" and objective_builder.fallback is not None:
        # The plan with the lowest import meets every constraint. It ignores
        # prices, but without it the house would keep an old schedule.
        logger.warning(
            "The solve for the lowest cost found no plan; using the one with the lowest import."
        )
        ctx.solver.restore_solution(objective_builder.fallback)
        status = "feasible"
        strategy_degraded = True

    if status == "infeasible":
        return (
            _no_schedule(bundle, battery_care, strategy_degraded),
            solver.last_status_proved_infeasible,
        )

    obj_val = ctx.solver.objective_value()

    # --- Extract schedule ---
    # For each time step, the solver has chosen setpoints for every device,
    # which each device reads into a DeviceSetpoint. Closed-loop device variables (steps the arbitration layer will
    # later mark zero_exchange_active) are deliberately NOT suppressed here —
    # see ADR 0008, "The solver still plans the power of the controlled
    # device".
    schedule = [
        ScheduleStep(
            t=t,
            grid_import_kw=ctx.solver.var_value(grid.import_[t]),
            grid_export_kw=ctx.solver.var_value(grid.export_[t]),
            devices={
                device.name: device.read_setpoint(
                    ctx, t, _eval_net_power(ctx, device.net_power(t))
                )
                for device in all_devices
            },
        )
        for t in ctx.T
    ]

    # The start of each run that this solve planned, as a wall-clock time.
    # bundle.solve_time_utc is already the 15-minute slot boundary (floored by
    # ReadinessState.snapshot()), so it is used directly as the step origin.
    recommended_starts: dict[str, datetime] = {}
    for device in all_devices:
        if isinstance(device, ChoosesStart):
            start_step = device.chosen_start_step(ctx)
            if start_step is not None:
                recommended_starts[device.name] = bundle.solve_time_utc + start_step * STEP

    result = SolveResult(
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
        naive_cost_eur=_compute_naive_cost(bundle, ctx, all_devices),
        optimised_cost_eur=grid_cost_eur(bundle, schedule, dt),
        soc_credit_eur=_compute_soc_credit(bundle, ctx, all_devices),
        schedule=schedule,
        deferrable_recommended_starts=recommended_starts,
        battery_care=battery_care,
    )
    return result, False


def _simple_start(
    ctx: ModelContext,
    grid: Grid,
    devices: Sequence[Device],
    bundle: SolveBundle,
    config: MimirheimConfig,
) -> list[tuple[Any, float]]:
    """Let the devices make a simple plan, one after the other, as a start for the solver.

    Each gets what the grid connection has left after the loads whose power is no
    decision, and after the devices before it. Batteries stay out of it.

    Args:
        ctx: The current solve context, with the constraints of all devices.
        grid: The grid connection.
        devices: All devices in the model.
        bundle: The runtime inputs of this solve.
        config: Static configuration, for the limits of the connection.

    Returns:
        Yes/no variables with their suggested values.
    """
    limit_kw = config.grid.import_limit_kw
    if config.constraints.max_import_kw is not None:
        limit_kw = min(limit_kw, config.constraints.max_import_kw)
    spare_kw = []
    for t in ctx.T:
        # A number is a power that is no decision. An expression is one that is.
        powers = [device.net_power(t) for device in devices]
        fixed_kw = sum(kw for kw in powers if isinstance(kw, (int, float)))
        spare_kw.append(limit_kw + fixed_kw)
    values: list[tuple[Any, float]] = []
    planning = [d for d in devices if isinstance(d, SuggestsStart)]
    for device in sorted(planning, key=lambda d: d.takes_what_is_left):
        plan = device.start_plan(ctx, bundle, spare_kw)
        values += plan.values
        spare_kw = [left - used for left, used in zip(spare_kw, plan.power_kw, strict=True)]
    # What is not left is what the house draws, or delivers when it is negative.
    return values + grid.start_values([limit_kw - left for left in spare_kw])


def _no_schedule(
    bundle: SolveBundle,
    battery_care: dict[str, BatteryCareStatus],
    strategy_degraded: bool = False,
) -> SolveResult:
    """Return the result of a cycle without a schedule."""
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


def _compute_naive_cost(
    bundle: SolveBundle, ctx: ModelContext, devices: Sequence[Device]
) -> float:
    """Compute the naive baseline cost in EUR over the horizon.

    The naive baseline represents operating without any storage dispatch:
    the household imports whatever PV cannot cover, and exports any PV surplus
    directly to the grid.

    ``Device.baseline_power_kw`` gives the power of each device. Flexible loads
    deliver the same service as in the plan, but timed the naive way. Without
    them, every kWh the plan moves to a cheaper hour would count against the
    plan as if the baseline never consumed it. Heat pumps and boilers count for
    the same reason. Panels count for what they can deliver, so that baseline
    and plan have the same physical limits.

    The totals ``base_load_forecast`` and ``pv_forecast`` in the bundle count
    only when no device replaces them, see ``Device.baseline_total``. The solver
    does not know a total without a device, so the plan leaves it out.

    Formula for each step t:

        net_kw = load[t] - production[t]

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
        bundle: Solve inputs providing prices and the household totals.
        ctx: The context of a solve that found a schedule.
        devices: All devices of that solve except the grid.

    Returns:
        Naive cost in EUR. Negative values indicate net export revenue.
    """
    replaced = {device.baseline_total for device in devices}
    baselines = [device.baseline_power_kw(ctx) for device in devices]
    if "base_load_forecast" not in replaced:
        baselines.append([-kw for kw in bundle.base_load_forecast])
    if "pv_forecast" not in replaced:
        baselines.append(bundle.pv_forecast)

    total = 0.0
    for t in ctx.T:
        # Device power is negative for a load.
        net_kw = -sum(power_kw[t] for power_kw in baselines)
        if net_kw >= 0.0:
            # Load exceeds PV: import the shortfall from the grid.
            total += net_kw * bundle.horizon_prices[t] * ctx.dt
        else:
            # PV exceeds load: export the surplus to the grid.
            # net_kw is negative; multiplying by export_price and dt gives a
            # negative contribution (revenue) when export_price > 0, or a
            # positive contribution (cost) when export_price < 0.
            total += net_kw * bundle.horizon_export_prices[t] * ctx.dt
    return total


def grid_cost_eur(bundle: SolveBundle, schedule: list[ScheduleStep], dt: float) -> float:
    """Compute the raw grid cash flow of a schedule in EUR.

    For a solved schedule this is ``optimised_cost_eur``. The gain threshold also
    uses it for the idle schedule, so that both are counted in the same way.

    Returns import cost minus export revenue across the horizon, with no
    adjustment for changes in stored energy. This is the number that appears
    on the electricity bill if storage were to remain frozen at its current
    state.

    Use ``soc_credit_eur`` to compare this figure fairly against
    ``naive_cost_eur``: ``effective_cost = optimised_cost_eur - soc_credit_eur``.

    Args:
        bundle: Solve inputs providing prices.
        schedule: A solved or an idle schedule.
        dt: Step duration in hours (always 0.25 for 15-minute steps).

    Returns:
        Raw grid cash flow in EUR.
    """
    return sum(
        step.grid_import_kw * bundle.horizon_prices[step.t] * dt
        - step.grid_export_kw * bundle.horizon_export_prices[step.t] * dt
        for step in schedule
    )


def _compute_soc_credit(
    bundle: SolveBundle, ctx: ModelContext, devices: Sequence[Device]
) -> float:
    """Compute the estimated future value of stored energy built up over the horizon.

    When the solver charges storage at cheap prices, the raw grid cash flow
    increases (import cost rises). This credit quantifies what that investment
    is worth: the net SOC increase at end-of-horizon, converted to its AC-side
    equivalent via discharge efficiency, valued at the average import price.

    Formula per device, with the fields of ``StoredEnergy``:

        soc_credit += avg_import_price * (final_kwh - initial_kwh) * output_efficiency

    The change is measured at the cell, not at the AC terminals, because
    the question the credit answers is how much energy remains available to
    discharge later. Charging losses never reach the cell and so are not
    stored energy; discharge losses mean a cell gives up more than the AC
    figure in order to deliver it. Summing the schedule's AC kW instead
    overstates the credit in both directions. ``output_efficiency`` converts the
    cell figure back to AC, which is what makes the credit comparable with
    ``optimised_cost_eur``.

    A device whose ``StoredEnergy`` has no ``initial_kwh`` gets no credit. That
    is the case for heat in a tank, although the objective gives it a value.

    A positive credit means the horizon ends with more stored energy than it
    started with. Subtract from ``optimised_cost_eur`` for a fair comparison
    against ``naive_cost_eur``.

    Args:
        bundle: Solve inputs providing import prices.
        ctx: The context of a solve that found a schedule.
        devices: All devices of that solve except the grid.

    Returns:
        Estimated future value of the net SOC change in EUR. May be negative
        when the horizon ends with less stored energy than it started with.
    """
    avg_import_price = sum(bundle.horizon_prices[t] for t in ctx.T) / len(ctx.T)

    credit = 0.0
    for device in devices:
        stored = device.stored_energy(ctx)
        if stored is None or stored.initial_kwh is None:
            continue
        gained_kwh = ctx.solver.var_value(stored.final_kwh) - stored.initial_kwh
        credit += avg_import_price * gained_kwh * stored.output_efficiency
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
        exclude={"mqtt": True}, exclude_none=True
    )
    (dump_dir / f"{ts}_input.json").write_text(
        json.dumps(input_dict, indent=2, default=str)
    )

    # Output file: post-processed for human readability.
    # bundle.solve_time_utc is the 15-minute slot boundary (floored by
    # ReadinessState.snapshot()), so step datetimes are derived directly from it.
    steps = []
    for step in result.schedule:
        t_dt = bundle.solve_time_utc + step.t * STEP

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
