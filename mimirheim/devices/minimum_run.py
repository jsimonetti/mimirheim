"""The minimum run rule: a compressor that starts must run for a number of steps.

Every device with ``min_run_steps`` uses ``add_min_run``. The end of the horizon
may always cut a run short, because that part of the plan is never executed. A
device that heats a tank may also end a run when nothing can take more heat. It
says when that is with one or more stop conditions. A device without conditions,
such as a space heating heat pump, can always run on and completes every run.

``tests/unit/test_minimum_run.py`` compares the constraints with the rule for
every on/off pattern of a short horizon.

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

# Two values of a stop condition that are closer than this are equal. They are
# computed in different ways, so rounding can leave a difference of 1e-14, which
# must not become a factor in the model. See ADR 0001, "Factors near zero".
_SAME_VALUE = 1e-6


def add_min_run(
    ctx: ModelContext,
    on: Mapping[int, Any],
    min_run_steps: int,
    conditions: Sequence[Callable[[int], StopCondition]] = (),
) -> None:
    """Keep a device on for its minimum run, or until it has to stop.

    A run shorter than ``min_run_steps`` may end only when there are conditions
    and all of them hold, or at the end of the horizon. See ADR 0007, "The
    minimum run".

    Args:
        ctx: The current solve context.
        on: Binary on/off variable of the device for each step.
        min_run_steps: The minimum run length. 0 and 1 mean that there is none.
        conditions: What must hold in the step in which a short run ends. Empty
            for a device that may never end a run early.
    """
    if min_run_steps <= 1:
        return
    for t in range(1, len(ctx.T)):
        # short_stop[t]: 1 if a run shorter than the minimum ends at the start
        # of step t. It may be continuous, because the rows below already push
        # it to 1 in that case, and leaving it at 0 is always allowed otherwise.
        # Without conditions it is the constant 0: no run may end early.
        short_stop = ctx.solver.add_var(lb=0.0, ub=1.0) if conditions else 0.0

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
            if when_full - least > _SAME_VALUE:
                ctx.solver.add_constraint(value >= least + (when_full - least) * short_stop)
