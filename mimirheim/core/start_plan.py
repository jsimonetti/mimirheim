"""Makes a simple plan for devices that heat in whole runs, as a start for the solver.

The solver begins with fractions of a step and rounds them. A compressor with a
minimum run can warm a room by almost its whole comfort band in one run, and then
nearly every rounding leaves the band. The solver can search for minutes without
finding a schedule, while a thermostat has no trouble at all. ``simple_plan`` is
that thermostat: heat as soon as a whole run fits, and otherwise wait.

The solver gets the result as a suggestion, see ``SolverBackend.suggest_start``.
It may ignore or change every part of it, so the plan does not have to be right.
See ADR 0013, "A start for the solver".

What this module does not do:
    - Look at prices. The solver does.
    - Plan cars and appliances. Those devices make their own ``StartPlan``.
    - Know any type of device. The devices describe what they heat.
"""

import math
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any

# Allows for rounding in sums of kW.
_ROUNDING_KW = 1e-9


@dataclass(frozen=True)
class HeatStore:
    """Something that a device heats: a tank, a room, or a heat demand.

    Attributes:
        start: Its state now: a temperature in C, or for a demand the number of
            steps that were heated.
        most: The highest state that heat may lead to.
        after: Returns the state at the end of step ``t``, given the state at its
            start and whether it is heated in that step.
    """

    start: float
    most: float
    after: Callable[[int, float, bool], float]


@dataclass(frozen=True)
class StartPlan:
    """What a device suggests as a start.

    Attributes:
        values: Yes/no variables of the solver, each with 0 or 1.
        power_kw: The power that the device then draws in each step, zero or more.
    """

    values: list[tuple[Any, float]]
    power_kw: list[float]


def demand_store(needed_kwh: float, step_kwh: float, min_run_steps: int = 1) -> HeatStore:
    """Describe a heat demand over the whole horizon to ``simple_plan``.

    Args:
        needed_kwh: The heat that is asked for.
        step_kwh: The heat that one step gives.
        min_run_steps: The minimum run, if it holds after the demand is met as well.
            More heat than is asked for is allowed, so the last run is then completed.
    """
    steps = math.ceil(needed_kwh / step_kwh - 1e-9)
    run = max(min_run_steps, 1)
    return HeatStore(
        start=0.0,
        most=float(math.ceil(steps / run) * run),
        after=lambda t, steps_done, heated: steps_done + heated,
    )


def simple_plan(
    stores: Sequence[HeatStore],
    *,
    power_kw: float,
    spare_kw: Sequence[float],
    min_run_steps: int,
    may_stop_when_full: bool,
) -> list[int | None]:
    """Heat as soon as a whole run fits, and stay off until then.

    Args:
        stores: What the device can heat, one at a time. The first one that has
            room for a step of heat gets it.
        power_kw: What the device draws while it heats.
        spare_kw: What the grid connection has left in each step.
        min_run_steps: The minimum run. 0 and 1 mean that there is none.
        may_stop_when_full: Whether a run may end early when no store can take
            another step of heat. The end of the horizon always may cut a run short.

    Returns:
        For each step the index of the store that is heated, or None.
    """
    horizon = len(spare_kw)
    states = [store.start for store in stores]
    plan: list[int | None] = []

    def advance(t: int, states: list[float], heated: int | None) -> list[float]:
        return [
            store.after(t, state, i == heated)
            for i, (store, state) in enumerate(zip(stores, states, strict=True))
        ]

    while len(plan) < horizon:
        # Try a run from this step on, and keep it only if it is complete.
        run: list[int | None] = []
        after_run = states
        complete = True
        for t in range(len(plan), min(len(plan) + max(min_run_steps, 1), horizon)):
            fits = [
                i
                for i, (store, state) in enumerate(zip(stores, after_run, strict=True))
                if store.after(t, state, True) <= store.most
            ]
            if not fits:
                complete = may_stop_when_full
                break
            if power_kw > spare_kw[t] + _ROUNDING_KW:
                complete = False
                break
            run.append(fits[0])
            after_run = advance(t, after_run, fits[0])
        if run and complete:
            plan += run
            states = after_run
        else:
            states = advance(len(plan), states, None)
            plan.append(None)
    return plan
