"""The minimum run rule of mimirheim/devices/minimum_run.py, for every on/off pattern.

The rule has two forms. ``add_min_run`` never lets a run end early, and
``add_min_run_until_full`` does so when nothing can take more heat. This checks
that both ask the same as long as something can.
"""

from collections.abc import Sequence
from itertools import groupby, product
from typing import Any

import pytest

from mimirheim.core.context import ModelContext
from mimirheim.core.solver_backend import CBCSolverBackend
from mimirheim.devices.minimum_run import add_min_run, add_min_run_until_full, declare_starts

STEPS = 5


def _strict(ctx: ModelContext, on: dict[int, Any], minimum: int) -> None:
    add_min_run(ctx, on, declare_starts(ctx, minimum), minimum)


def _never_full(ctx: ModelContext, on: dict[int, Any], minimum: int) -> None:
    amount = ctx.solver.add_var(lb=0.0, ub=0.0)
    add_min_run_until_full(ctx, on, minimum, [lambda t: (amount, 0.0, 1.0)])


def _full(ctx: ModelContext, on: dict[int, Any], minimum: int) -> None:
    amount = ctx.solver.add_var(lb=1.0, ub=1.0)
    add_min_run_until_full(ctx, on, minimum, [lambda t: (amount, 0.0, 1.0)])


def _allowed(form: Any, minimum: int) -> set[Sequence[int]]:
    """Return the on/off patterns that the constraints leave possible."""
    allowed = set()
    for pattern in product((0, 1), repeat=STEPS):
        ctx = ModelContext(CBCSolverBackend(), horizon=STEPS, dt=0.25)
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


@pytest.mark.parametrize("form", [_strict, _never_full])
@pytest.mark.parametrize("minimum", [0, 1, 2, 3, 6])
def test_a_run_lasts_for_the_minimum_or_until_the_end_of_the_horizon(
    form: Any, minimum: int
) -> None:
    patterns = set(product((0, 1), repeat=STEPS))
    assert _allowed(form, minimum) == {p for p in patterns if _keeps_the_minimum(p, minimum)}


def test_any_run_may_end_when_nothing_can_take_more_heat() -> None:
    assert len(_allowed(_full, 3)) == 2**STEPS
