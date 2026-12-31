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
``settle_shortfalls`` keeps that as small as possible. See ADR 0013.

This module is shared by the device classes and called by the model builder. It
knows nothing about any type of device, reads no configuration and does no I/O.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping, Sequence
from typing import Any

from mimirheim.core.context import ModelContext, Shortfall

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
        that is ``most_kwh``, or less when the rest of the house needs that. With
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
            "%s: the heat demand of %.1f kWh is out of reach. The heat pump can deliver at most "
            "%.1f kWh within the horizon, so that is what is planned.",
            device,
            needed_kwh,
            most_kwh,
        )
    # missing: heat in kWh that even most_kwh is short of, when for example the
    # connection cannot carry the heat pump in every step.
    missing = ctx.solver.add_var(lb=0.0, ub=most_kwh)
    ctx.shortfalls.append(Shortfall(device, [missing], 1.0))
    return most_kwh - missing


def settle_shortfalls(ctx: ModelContext, time_limit_seconds: float) -> str:
    """Make all shortfalls as small as the household allows, and fix them there.

    Solves the model once for the smallest total shortfall, without any costs.
    The real objective then cannot trade recovery for money. Call this when the
    model is complete except for the objective. Without shortfalls it does
    nothing.

    Args:
        ctx: The current solve context.
        time_limit_seconds: Time budget for this solve.

    Returns:
        The status of that solve, or ``"optimal"`` when there was nothing to
        settle. After ``"infeasible"`` a model with ``ctx.limits_may_give`` must be
        given up: nothing keeps its shortfalls small.
    """
    if not ctx.shortfalls:
        return "optimal"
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
        if shortfall.limit is not None:
            if max(values) > _WORTH_A_WARNING:
                logger.warning(
                    "%s: %s cannot be kept. The schedule misses it by %s%.2f %s%s.",
                    shortfall.device,
                    shortfall.limit,
                    "up to " if len(values) > 1 else "",
                    max(values),
                    shortfall.unit,
                    ", as little as the house allows"
                    if status == "optimal"
                    else ". The time limit left no proof that this is the least possible",
                )
        elif max(values) > _SETTLED_SLACK:
            logger.info(
                "%s recovers more slowly, or delivers less, than it could on its own, because "
                "of the rest of the house.",
                shortfall.device,
            )
    return status
