"""The minimum run rule: a compressor that starts must run for a number of steps.

Every device with ``min_run_steps`` uses this module. The end of the horizon may
always cut a run short, because that part of the plan is never executed. The
rule has two forms:

- ``add_min_run`` is for a heat pump that can always run on. A run that starts
  before the end of the horizon lasts for the whole minimum.
- ``add_min_run_until_full`` is for a device that heats a tank. A run may also
  end when nothing can take more heat.

``add_min_run`` asks the same as ``add_min_run_until_full`` with a tank that is
never full, but in other rows of the model. ``tests/unit/test_minimum_run.py``
compares both with the rule for every on/off pattern of a short horizon.

What this module does not do:
    - Say when a tank or a house is full. The devices do, with a ``StopCondition``.
    - Know whether a device was already running before step 0. No input says so.
"""

from collections.abc import Callable, Mapping, Sequence
from typing import Any

from mimirheim.core.context import ModelContext

# In a step in which nothing can take more heat, the first value is at least
# the last one. In every other step it is at least the second one.
type StopCondition = tuple[Any, float, float]


def declare_starts(ctx: ModelContext, min_run_steps: int) -> dict[int, Any]:
    """Declare the variables that ``add_min_run`` needs.

    Args:
        ctx: The current solve context.
        min_run_steps: The minimum run length. 0 and 1 mean that there is none.

    Returns:
        A binary for each step after step 0: 1 if the device turns on at that
        step. Empty without a minimum.
    """
    if min_run_steps <= 1:
        return {}
    return {t: ctx.solver.add_var(lb=0.0, ub=1.0, integer=True) for t in ctx.T[1:]}


def add_min_run(
    ctx: ModelContext, on: Mapping[int, Any], start: Mapping[int, Any], min_run_steps: int
) -> None:
    """Keep a device on for its minimum run, or until the end of the horizon.

    See IMPLEMENTATION_DETAILS.md §8, subsection "Thermal boiler and DHW tank
    dynamics", for how ``start`` works.

    Args:
        ctx: The current solve context.
        on: Binary on/off variable of the device for each step.
        start: The variables from ``declare_starts``.
        min_run_steps: The minimum run length. 0 and 1 mean that there is none.
    """
    if min_run_steps <= 1:
        return

    n = len(ctx.T)

    # A run that starts at step 0 has no start[t] variable, because there is
    # no earlier step to compare with. Its minimum is set directly.
    for tau in range(1, min_run_steps):
        if tau < n:
            ctx.solver.add_constraint(on[tau] >= on[0])

    for t in range(1, n):
        # start[t] is 1 when the device is on at t and was off before. Without
        # the first row no start would be noticed. The second one keeps start[t]
        # at 0 while the device is off.
        ctx.solver.add_constraint(start[t] >= on[t] - on[t - 1])
        ctx.solver.add_constraint(start[t] <= on[t])

        # A start keeps the device on for the rest of the minimum.
        for tau in range(1, min_run_steps):
            if t + tau < n:
                ctx.solver.add_constraint(on[t + tau] >= start[t])


def add_min_run_until_full(
    ctx: ModelContext,
    on: Mapping[int, Any],
    min_run_steps: int,
    conditions: Sequence[Callable[[int], StopCondition]],
) -> None:
    """Keep a device that heats a tank on for its minimum run, or until it has to stop.

    A run shorter than ``min_run_steps`` may end only when every condition
    holds, or at the end of the horizon. See IMPLEMENTATION_DETAILS.md §8,
    subsection "Minimum run of a device that heats a tank".

    Args:
        ctx: The current solve context.
        on: Binary on/off variable of the device for each step.
        min_run_steps: The minimum run length. 0 and 1 mean that there is none.
        conditions: What must hold in the step in which a short run ends.
    """
    if min_run_steps <= 1:
        return
    for t in range(1, len(ctx.T)):
        # short_stop[t]: 1 if a run shorter than the minimum ends at the start
        # of step t. It may be continuous, because the rows below already push
        # it to 1 in that case, and leaving it at 0 is always allowed otherwise.
        short_stop = ctx.solver.add_var(lb=0.0, ub=1.0)

        # The device stops at t and was off k steps ago, or that was before the
        # horizon. Then the run was shorter than the minimum. Without these
        # rows any run could end early.
        stops = on[t - 1] - on[t]
        for k in range(2, min(min_run_steps, t) + 1):
            ctx.solver.add_constraint(stops - on[t - k] <= short_stop)
        if t < min_run_steps:
            ctx.solver.add_constraint(stops <= short_stop)

        # A short stop needs a full tank. With short_stop at 0 the row asks
        # only for the least value that is possible anyway.
        for condition in conditions:
            value, least, when_full = condition(t)
            if when_full > least:
                ctx.solver.add_constraint(value >= least + (when_full - least) * short_stop)
