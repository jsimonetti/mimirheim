"""Lets a device miss a limit that it cannot keep, by as little as possible.

A tank above its setpoint, a cold room or a battery below its minimum cannot be
inside its range at the end of the first step. With only the normal limits the
whole house would get no schedule. ``allow_recovery`` replaces the limits of
such a device by the best that it can do on its own, step by step, and
``settle_shortfalls`` finds out how much of that the rest of the house allows.
``reachable_demand`` does the same for a heat demand that is too high.

A state that starts inside its range is not touched: it gets no extra variables
or constraints, so its limits stay hard and the solve time does not change. Only
when that gives no schedule at all, ``build_and_solve`` builds the model again
with ``ctx.limits_may_give``. ``allow_shortfall`` then lets a comfort band, the
lowest temperature of a tank, a heat demand or a departure target give way, and
``allow_overrun`` the window of an appliance. The grid connection does the same
for loads and panels whose power is above its limit, see ``Grid.above_limit``.
``settle_shortfalls`` keeps all that as small as possible. See ADR 0013.

This module is shared by the device classes and called by the model builder. It
knows nothing about any type of device, reads no configuration and does no I/O.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime, timedelta
from typing import Any

from mimirheim.core.context import ModelContext, Shortfall, WindowOverrun

logger = logging.getLogger("mimirheim.solver")

# A state this close to its limit counts as inside. It only absorbs the
# rounding of a measured percentage that was converted to kWh.
_AT_LIMIT = 1e-9

# Slack on a shortfall that was read back from the solver. The solver keeps to its
# constraints to about 1e-6 each, and those errors add up over the steps. With
# 1e-6 here, it sometimes found no schedule in a later solve.
_SETTLED_SLACK = 1e-5

# A shortfall below this is rounding: 1 Wh, or a thousandth of a degree.
_WORTH_A_WARNING = 1e-3


def allow_recovery(
    ctx: ModelContext,
    *,
    device: str,
    state: Mapping[int, Any],
    start: float,
    low: float,
    high: float,
    best: Callable[[int, float], float],
    kwh_per_unit: float,
    worst: float | None = None,
    always_possible: bool = False,
) -> dict[int, Any]:
    """Let a state that is measured outside its range return to it.

    ``state[t]`` are the variables that the device keeps between ``low`` and
    ``high``. The returned expressions are the real state, which may be outside
    by as much as the device cannot help. The device must use them wherever it
    means the real state, and keep its limits on ``state``. During recovery
    ``state[t]`` is then the real state, moved to the nearest limit.

    Args:
        ctx: The current solve context.
        device: Name of the device, for the log.
        state: Solver variable for the state at the end of each step.
        start: The measured state.
        low: Lower end of the range.
        high: Upper end of the range.
        best: Returns the state at the end of step ``t`` that is closest to the
            range, given the state at its start. It may promise too much, for
            example by ignoring a minimum power, but never too little.
        kwh_per_unit: Energy in kWh for one unit of the state.
        worst: The state that is physically the farthest outside, such as an
            empty battery. None if there is no such limit.
        always_possible: Whether the device can always do ``best``, whatever the
            rest of the house does. True for a heater that only has to stay off.

    Returns:
        The real state at the end of each step: ``state`` itself when ``start``
        lies in its range.
    """
    if low - _AT_LIMIT <= start <= high + _AT_LIMIT:
        return dict(state)

    below = start < low
    real: dict[int, Any] = {}
    late: list[Any] = []
    reached = start
    for t in ctx.T:
        # unavoidable: how far outside its range the state still is when the
        # device does all it can. A plain number, not a decision.
        reached = best(t, reached)
        unavoidable = max(0.0, low - reached if below else reached - high)
        outside: Any = unavoidable
        if not always_possible:
            # late[t]: how much further outside the state is, because something
            # else in the house is in the way. Without it, for example a
            # connection that cannot carry the device would give no schedule.
            room = 1e30 if worst is None else abs(worst - (low if below else high)) - unavoidable
            late.append(ctx.solver.add_var(lb=0.0, ub=max(0.0, room)))
            outside = late[-1] + unavoidable
        real[t] = state[t] - outside if below else state[t] + outside
    if late:
        ctx.shortfalls.append(Shortfall(device, late, kwh_per_unit))
    return real


def allow_shortfall(
    ctx: ModelContext,
    *,
    device: str,
    limit: str,
    unit: str,
    most: Sequence[float],
    kwh_per_unit: float = 1.0,
) -> list[Any]:
    """Let a device miss a limit, by as little as the household allows.

    Call this only when ``ctx.limits_may_give``. The device adds the returned
    amounts to its side of the limit.

    Args:
        ctx: The current solve context.
        device: Name of the device, for the log.
        limit: The limit in words for the user, see ``Shortfall``.
        unit: Unit of the amounts.
        most: The highest amount that can be needed. One value for a limit that
            applies once, or one per step.
        kwh_per_unit: Energy in kWh for one unit.

    Returns:
        How far the device stays behind the limit: one solver variable for each
        value in ``most``.
    """
    # missing: how far the device is from its limit, in ``unit``. Zero or more, so
    # that keeping one limit with room to spare cannot make up for another.
    missing = [ctx.solver.add_var(lb=0.0, ub=amount) for amount in most]
    ctx.shortfalls.append(Shortfall(device, missing, kwh_per_unit, limit, unit))
    return missing


def allow_overrun(
    ctx: ModelContext, *, device: str, latest: datetime, late_starts: Mapping[int, Any]
) -> Any:
    """Let an appliance run after its window, or not at all, only if it must.

    Call this only when ``ctx.limits_may_give``. The device requires that one of
    its starts is chosen, or the returned variable is 1.

    Args:
        ctx: The current solve context.
        device: Name of the appliance, for the log.
        latest: The end of its window.
        late_starts: The binary variable of each start that is too late, by the
            number of steps that it is later than the last start in time.

    Returns:
        A binary variable: 1 if the appliance is left out of the schedule.
    """
    left_out = ctx.solver.add_var(lb=0.0, ub=1.0, integer=True)
    ctx.overruns.append(WindowOverrun(device, latest, dict(late_starts), left_out))
    return left_out


def reachable_demand(
    ctx: ModelContext, *, device: str, needed_kwh: float, most_kwh: float
) -> Any:
    """Return the heat that a heat pump must deliver within the horizon.

    Args:
        ctx: The current solve context.
        device: Name of the heat pump, for the log.
        needed_kwh: Heat that is asked for.
        most_kwh: The most that the heat pump can deliver on its own.

    Returns:
        ``needed_kwh`` when that is within reach. Otherwise a solver expression
        that is ``most_kwh``, or less when something else comes first. With
        ``ctx.limits_may_give`` it can also be less than ``needed_kwh``.
    """
    if needed_kwh <= most_kwh + _SETTLED_SLACK:
        required = min(needed_kwh, most_kwh)
        if not ctx.limits_may_give:
            return required
        limit = f"the heat demand of {needed_kwh:.1f} kWh"
        [missing] = allow_shortfall(ctx, device=device, limit=limit, unit="kWh", most=[required])
        return required - missing
    # The first attempt of the same solve has logged this already.
    if not ctx.limits_may_give:
        logger.warning(
            # A schedule that misses the lowest temperature of a tank can give the house more.
            "%s: the heat demand of %.1f kWh is out of reach with every limit kept. The heat pump "
            "can then deliver at most %.1f kWh within the horizon.",
            device,
            needed_kwh,
            most_kwh,
        )
    # missing: heat in kWh that even most_kwh is short of, when for example the
    # connection cannot carry the heat pump in every step.
    missing = ctx.solver.add_var(lb=0.0, ub=most_kwh)
    ctx.shortfalls.append(Shortfall(device, [missing], 1.0))
    return most_kwh - missing


def _what_is_proven(*, smallest: bool, must_give: bool) -> tuple[str, str]:
    """Return the words of a warning that say what is certain about a limit that is missed.

    Args:
        smallest: Whether no schedule misses less. That is a proof as well that
            the limit cannot be kept.
        must_give: Whether it is proven that not every limit can be kept.

    Returns:
        What to say of the limit, and the end of the message.
    """
    if smallest:
        return "cannot be kept", ", as little as the house allows"
    if must_give:
        return (
            "cannot be kept",
            ". The time limit left no proof that this is the least possible",
        )
    return "is not kept", ". The time limit left no proof that it cannot be kept"


def settle_shortfalls(
    ctx: ModelContext,
    time_limit_seconds: float,
    *,
    solve_time_utc: datetime,
    recheck_seconds: float,
    must_give: bool = True,
) -> str:
    """Make all shortfalls as small as the household allows, and fix them there.

    Grid power above a limit comes first, then appliances that may run after their
    window, each in a solve of its own: everything else in the house gives way
    before a limit of the grid does, and every other limit before a window. The first
    solve fixes only the total above a limit. In which steps it falls is fixed after the
    last solve here, so a tank can have the division that suits it, and costs have no say.

    Solves the model once for the smallest total shortfall, without any costs.
    The real objective then cannot trade recovery for money. Call this when the
    model is complete except for the objective. Without shortfalls it does
    nothing.

    When that solve runs out of time, its plan can be far from the smallest. One
    more solve then checks which devices can recover as fast as on their own.

    Args:
        ctx: The current solve context.
        time_limit_seconds: Time budget for this solve.
        solve_time_utc: Start of the first step, for the log.
        recheck_seconds: Time budget for the check after an unfinished solve, on top
            of ``time_limit_seconds``.
        must_give: Whether it is proven that not every limit can be kept. Without
            that proof, a warning about a limit says so, unless this solve finds
            the smallest shortfall, which is a proof as well.

    Returns:
        The status of that solve, or ``"optimal"`` when there was nothing to
        settle. After ``"infeasible"`` a model with ``ctx.limits_may_give`` must be
        given up: nothing keeps its shortfalls small. ``"optimal"`` only if
        every one of these solves was.
    """
    before = "optimal"
    if ctx.excesses:
        started = time.monotonic()
        before = _settle_excesses(ctx, time_limit_seconds / 2)
        time_limit_seconds -= min(time.monotonic() - started, time_limit_seconds / 2)
    grid_claim = _what_is_proven(smallest=before == "optimal", must_give=must_give)
    late: list[tuple[int, int]] = []
    windows = "optimal"
    if ctx.overruns and before != "infeasible":
        started = time.monotonic()
        windows, late = _settle_overruns(ctx, time_limit_seconds / 2)
        time_limit_seconds -= min(time.monotonic() - started, time_limit_seconds / 2)
        before = before if windows == "optimal" else windows
    if before == "infeasible":
        return before
    if not ctx.shortfalls:
        _fix_excesses_per_step(ctx, grid_claim, solve_time_utc=solve_time_utc)
        _warn_of_overruns(ctx, late, windows, must_give=must_give)
        return before
    total: Any = 0.0
    for shortfall in ctx.shortfalls:
        for amount in shortfall.amounts:
            total = total + shortfall.kwh_per_unit * amount
    ctx.solver.set_objective_minimize(total)
    # exact: the usual gap is a share of the total. Beside one large shortfall it
    # would allow a needless one for a limit that can be kept.
    if ctx.limits_may_give:
        status = ctx.solver.solve(time_limit_seconds=time_limit_seconds, exact=True)
    else:
        status = ctx.solver.solve(time_limit_seconds=time_limit_seconds)
    found = status != "infeasible"
    if not found and ctx.limits_may_give:
        return status
    if not found:
        logger.log(
            # A second attempt may still give a schedule, with its own warning.
            logging.INFO if ctx.solver.last_status_proved_infeasible else logging.WARNING,
            "Found no schedule while looking for the fastest recovery of %s; requiring the best "
            "that each device can do.",
            ", ".join(s.device for s in ctx.shortfalls),
        )
    # Read everything before the first new constraint, which discards the solution.
    settled = [
        [max(0.0, ctx.solver.var_value(amount)) if found else 0.0 for amount in s.amounts]
        for s in ctx.shortfalls
    ]
    for shortfall, values in zip(ctx.shortfalls, settled, strict=True):
        for amount, value in zip(shortfall.amounts, values, strict=True):
            ctx.solver.add_constraint(amount <= value + _SETTLED_SLACK)
    if status == "feasible":
        settled = _recover_at_best(ctx, settled, total, recheck_seconds)
    # After the check, which can still choose another division of the same total.
    _fix_excesses_per_step(ctx, grid_claim, solve_time_utc=solve_time_utc)
    _warn_of_overruns(ctx, late, windows, must_give=must_give)
    for shortfall, values in zip(ctx.shortfalls, settled, strict=True):
        if shortfall.limit is not None:
            if max(values) > _WORTH_A_WARNING:
                claim, proof = _what_is_proven(
                    smallest=status == before == "optimal", must_give=must_give
                )
                logger.warning(
                    "%s: %s %s. The schedule misses it by %s%.2f %s%s.",
                    shortfall.device,
                    shortfall.limit,
                    claim,
                    "up to " if len(values) > 1 else "",
                    max(values),
                    shortfall.unit,
                    proof,
                )
        elif max(values) > _SETTLED_SLACK:
            logger.info(
                # The solver does not say what is in the way, so this names no single cause.
                "%s recovers more slowly, or delivers less, than the most that it could do. The "
                "cause can be the rest of the house, or the device itself, such as hot water or "
                "a minimum run.",
                shortfall.device,
            )
    return before if status == "optimal" else status


def _recover_at_best(
    ctx: ModelContext, settled: list[list[float]], total: Any, time_limit_seconds: float
) -> list[list[float]]:
    """Require the best that a device can do on its own, if the house has a schedule for that.

    Call this after a solve that ran out of time. Its plan can let a device fall
    short for no reason, such as a tank that is warm again and then cools for hours.
    The plan stays the worst that is allowed, so this never costs a schedule. See
    ADR 0013, "A recovery that is not finished".

    Args:
        ctx: The current solve context. Its shortfalls are already limited to
            ``settled``.
        settled: The shortfalls of that plan, as in ``ctx.shortfalls``.
        total: The objective of that solve.
        time_limit_seconds: Time budget for the solve in this function.

    Returns:
        ``settled``, with zeros for each device that has to do its best.
    """
    # Only a shortfall without a limit of its own counts from the best of the device.
    behind = [
        i
        for i, shortfall in enumerate(ctx.shortfalls)
        if shortfall.limit is None and max(settled[i]) > _SETTLED_SLACK
    ]
    if not behind:
        return settled
    plan = ctx.solver.keep_solution()
    # lags[i]: 1 if device i may fall short as in the plan above, 0 if it must do its
    # best. It has no unit, and it scales the limit on each shortfall of the device.
    lags = {i: ctx.solver.add_var(lb=0.0, ub=1.0, integer=True) for i in behind}
    lost: Any = 0.0
    for i, lag in lags.items():
        shortfall = ctx.shortfalls[i]
        for amount, value in zip(shortfall.amounts, settled[i], strict=True):
            ctx.solver.add_constraint(amount <= value * lag + _SETTLED_SLACK)
        # What the device may fall short by, in kWh. So when two devices cannot
        # both do their best, the one that lost the most does.
        lost = lost + shortfall.kwh_per_unit * sum(settled[i]) * lag
    ctx.solver.set_objective_minimize(lost)
    if ctx.solver.solve(time_limit_seconds=time_limit_seconds) == "infeasible":
        # No answer in time, so the limits stay as they were. The next solve goes on
        # from the plan that led to them.
        ctx.solver.set_objective_minimize(total)
        ctx.solver.restore_solution(plan)
        return settled
    # Read everything before the first new constraint, which discards the solution.
    still = {i: round(ctx.solver.var_value(lag)) for i, lag in lags.items()}
    for i, lag in lags.items():
        ctx.solver.add_constraint(lag <= still[i])
    return [
        [0.0] * len(values) if still.get(i) == 0 else values for i, values in enumerate(settled)
    ]


def _settle_excesses(ctx: ModelContext, time_limit_seconds: float) -> str:
    """Make the total grid power above the limits as small as possible, and fix that total.

    The limits of the connection come before the caps of ``constraints``. The first
    can trip a fuse, and the second are a wish.

    Several divisions over the steps can have the same total, and one may leave a tank
    less room than another. So ``_fix_excesses_per_step`` comes later.

    Args:
        ctx: The current solve context, with ``ctx.limits_may_give``.
        time_limit_seconds: Time budget for these solves.

    Returns:
        The status of the solves: ``"optimal"`` only if each of them was. After
        ``"infeasible"`` the model must be given up.
    """
    groups = [[e for e in ctx.excesses if e.is_connection is kind] for kind in (True, False)]
    groups = [group for group in groups if group]
    outcome = "optimal"
    for group in groups:
        above = [kw for excess in group for kw in excess.above_kw.values()]
        total: Any = 0.0
        for kw in above:
            total = total + kw
        ctx.solver.set_objective_minimize(total)
        status = ctx.solver.solve(time_limit_seconds=time_limit_seconds / len(groups), exact=True)
        if status == "infeasible":
            return status
        outcome = outcome if status == "optimal" else status
        # The sum over the steps, in kW, may not become larger than it is in this plan.
        least = sum(max(0.0, ctx.solver.var_value(kw)) for kw in above)
        if least > _SETTLED_SLACK:
            ctx.solver.add_constraint(total <= least + _SETTLED_SLACK)
            continue
        # Nothing to divide. A limit per step says the same, and the solver is faster with it.
        for kw in above:
            ctx.solver.add_constraint(kw <= _SETTLED_SLACK)
    return outcome


def _fix_excesses_per_step(
    ctx: ModelContext, grid_claim: tuple[str, str], *, solve_time_utc: datetime
) -> None:
    """Keep the power above the limits as it is in the last plan, in each step.

    A later solve can then not move the excess for money.

    Args:
        ctx: The current solve context, with a plan in the solver.
        grid_claim: What to say of the limits, from ``_what_is_proven``.
        solve_time_utc: Start of the first step, for the log.
    """
    claim, proof = grid_claim
    # Read everything before the first new constraint, which discards the solution.
    settled = [
        {t: max(0.0, ctx.solver.var_value(above)) for t, above in excess.above_kw.items()}
        for excess in ctx.excesses
    ]
    for excess, values in zip(ctx.excesses, settled, strict=True):
        for t, above in excess.above_kw.items():
            ctx.solver.add_constraint(above <= values[t] + _SETTLED_SLACK)
        worst = max(values, key=lambda t: values[t])
        if values[worst] <= _WORTH_A_WARNING:
            continue
        when = solve_time_utc + timedelta(hours=worst * ctx.dt)
        logger.warning(
            "%s %s for devices whose power cannot be changed: %s at %s. The schedule "
            "exceeds it by up to %.2f kW%s.",
            excess.name[0].upper() + excess.name[1:],
            claim,
            excess.devices[worst],
            when.astimezone(UTC).strftime("%Y-%m-%d %H:%M UTC"),
            values[worst],
            proof,
        )


def _settle_overruns(
    ctx: ModelContext, time_limit_seconds: float
) -> tuple[str, list[tuple[int, int]]]:
    """Leave out as few appliances as possible, start the rest as soon as possible, and fix that.

    Args:
        ctx: The current solve context, with ``ctx.limits_may_give``.
        time_limit_seconds: Time budget for this solve.

    Returns:
        The status of that solve, and for each of ``ctx.overruns`` whether it is left out
        (1 or 0) and by how many steps it is late. After ``"infeasible"`` nothing is fixed.
    """
    # Leaving out one appliance counts for more than all steps together that the
    # others can be late, so it never happens to have them start sooner. All
    # numbers are whole, so no rounding of the solver can hide a step.
    most_late = sum(max(overrun.late_starts, default=0) for overrun in ctx.overruns)
    total: Any = 0.0
    for overrun in ctx.overruns:
        total = total + (most_late + 1) * overrun.left_out
        for steps, start in overrun.late_starts.items():
            total = total + steps * start
    ctx.solver.set_objective_minimize(total)
    status = ctx.solver.solve(time_limit_seconds=time_limit_seconds, exact=True)
    if status == "infeasible":
        return status, []
    # Read everything before the first new constraint, which discards the solution.
    settled = [
        (
            round(ctx.solver.var_value(overrun.left_out)),
            sum(
                steps * round(ctx.solver.var_value(start))
                for steps, start in overrun.late_starts.items()
            ),
        )
        for overrun in ctx.overruns
    ]
    for overrun, (left_out, late) in zip(ctx.overruns, settled, strict=True):
        ctx.solver.add_constraint(overrun.left_out <= left_out)
        if overrun.late_starts:
            # The run starts at most as many steps too late as was just found.
            lateness = sum(steps * start for steps, start in overrun.late_starts.items())
            ctx.solver.add_constraint(lateness <= late)
    return status, settled


def _warn_of_overruns(
    ctx: ModelContext, settled: Sequence[tuple[int, int]], status: str, *, must_give: bool
) -> None:
    """Log which appliances run after their window, or not at all.

    Args:
        ctx: The current solve context.
        settled: What ``_settle_overruns`` found. Empty when there are no such appliances.
        status: The status of its solve.
        must_give: See ``settle_shortfalls``.
    """
    claim, _ = _what_is_proven(smallest=status == "optimal", must_give=must_give)
    # What a delay and a missing run mean, and what is not proven about them.
    if claim == "cannot be kept":
        soonest = ", as soon as it fits"
        no_later_start = ", and a later start within the horizon does not fit either"
        doubt = " The time limit left no proof that the house has nothing better."
    else:
        soonest = no_later_start = ""
        doubt = " The time limit left no proof that it cannot be kept."
    proof = "" if status == "optimal" else doubt
    for overrun, (left_out, late) in zip(ctx.overruns, settled, strict=True):
        ends = overrun.latest.astimezone(UTC).strftime("%Y-%m-%d %H:%M UTC")
        if left_out:
            logger.warning(
                "%s: the window that ends at %s %s%s. The schedule leaves it out.%s",
                overrun.device,
                ends,
                claim,
                no_later_start,
                proof,
            )
        elif late:
            logger.warning(
                "%s: the window that ends at %s %s. The schedule starts it %.0f "
                "minutes later than the window allows%s.%s",
                overrun.device,
                ends,
                claim,
                late * ctx.dt * 60,
                soonest,
                proof,
            )
