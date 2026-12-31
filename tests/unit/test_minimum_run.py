"""The minimum run rule of mimirheim/devices/minimum_run.py, for every on/off pattern.

A device without stop conditions never ends a run early. One with conditions
does so only when all of them hold, that is, when nothing can take more heat.
"""

from collections.abc import Sequence
from itertools import groupby, product
from typing import Any

import pytest

from mimirheim.core.context import ModelContext
from mimirheim.core.solver_backend import CBCSolverBackend
from mimirheim.devices.minimum_run import add_min_run

STEPS = 5


def _no_conditions(ctx: ModelContext, on: dict[int, Any], minimum: int) -> None:
    add_min_run(ctx, on, minimum)


def _never_full(ctx: ModelContext, on: dict[int, Any], minimum: int) -> None:
    amount = ctx.solver.add_var(lb=0.0, ub=0.0)
    add_min_run(ctx, on, minimum, [lambda t: (amount, 0.0, 1.0)])


def _one_of_two_full(ctx: ModelContext, on: dict[int, Any], minimum: int) -> None:
    empty, full = ctx.solver.add_var(lb=0.0, ub=0.0), ctx.solver.add_var(lb=1.0, ub=1.0)
    add_min_run(ctx, on, minimum, [lambda t: (full, 0.0, 1.0), lambda t: (empty, 0.0, 1.0)])


def _full(ctx: ModelContext, on: dict[int, Any], minimum: int) -> None:
    amount = ctx.solver.add_var(lb=1.0, ub=1.0)
    add_min_run(ctx, on, minimum, [lambda t: (amount, 0.0, 1.0)])


def _allowed(form: Any, minimum: int) -> set[Sequence[int]]:
    """Return the on/off patterns that the constraints leave possible."""
    allowed = set()
    for pattern in product((0, 1), repeat=STEPS):
        # One thread, because this file does 512 solves. With worker threads, a solve now
        # and then waits 10 seconds (ADR 0001, "Known limitation: a wait of 10 seconds").
        ctx = ModelContext(CBCSolverBackend(threads=1), horizon=STEPS, dt=0.25)
        on = {t: ctx.solver.add_var(lb=value, ub=value, integer=True) for t, value in enumerate(pattern)}
        form(ctx, on, minimum)
        ctx.solver.set_objective_minimize(sum(on.values()))
        if ctx.solver.solve() != "infeasible":
            allowed.add(pattern)
    return allowed


def _keeps_the_minimum(pattern: Sequence[int], minimum: int) -> bool:
    """Return whether each run is long enough or reaches the end of the horizon."""
    end = 0
    for running, steps in groupby(pattern):
        length = len(list(steps))
        end += length
        if running and length < minimum and end < STEPS:
            return False
    return True


@pytest.mark.parametrize("form", [_no_conditions, _never_full, _one_of_two_full])
@pytest.mark.parametrize("minimum", [0, 1, 2, 3, 6])
def test_a_run_lasts_for_the_minimum_or_until_the_end_of_the_horizon(
    form: Any, minimum: int
) -> None:
    patterns = set(product((0, 1), repeat=STEPS))
    assert _allowed(form, minimum) == {p for p in patterns if _keeps_the_minimum(p, minimum)}


def test_any_run_may_end_when_nothing_can_take_more_heat() -> None:
    assert len(_allowed(_full, 3)) == 2**STEPS


def test_a_difference_of_rounding_gives_no_constraint() -> None:
    """A tank that is full at its lowest temperature may end every run early.

    The two temperatures are then equal, but computed in different ways. A
    difference of 7e-15 as a factor in the model made CBC return values that
    were a hundred times further off than usual (ADR 0001, "Factors near zero").
    """
    ctx = ModelContext(CBCSolverBackend(threads=1), horizon=STEPS, dt=0.25)
    on = {t: ctx.solver.add_var(ub=1.0, integer=True) for t in ctx.T}
    temperature = ctx.solver.add_var(ub=60.0)
    add_min_run(ctx, on, 1 + STEPS, [lambda t: (temperature, 55.55, 55.55 + 7.1e-15)])
    rows_with_rounding = ctx.solver.model_stats()[1]

    other = ModelContext(CBCSolverBackend(threads=1), horizon=STEPS, dt=0.25)
    on = {t: other.solver.add_var(ub=1.0, integer=True) for t in other.T}
    temperature = other.solver.add_var(ub=60.0)
    add_min_run(other, on, 1 + STEPS, [lambda t: (temperature, 55.55, 55.55)])

    assert rows_with_rounding == other.solver.model_stats()[1]
