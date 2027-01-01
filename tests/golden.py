"""Runs golden scenarios and compares their outcome with ``golden.json``.

A golden records what a schedule achieves, not the schedule itself, because
different schedules can be equally good. ``Outcome`` is the content of the
file. ``input.json`` is a ``SolveBundle``, with the forecasts already on the
15-minute grid.

**Costs.** The net cost is the grid cost minus the credit for stored energy. The
grid cost alone is no use: energy can be stored or sold at almost the same
objective. Within the solver gap, the grid cost of
``pv_staged_negative_export_medium_battery`` can be anything from 0.000 to
0.044 EUR.

**Tolerance.** The solver stops within 0.5 % of the best objective, so two right solves
can differ by that much. The objective is in EUR/h, so 0.5 % of it times 0.25 h
is the gap in EUR. The net cost can move a little further than the gap, because
the objective also counts wear, and because the ``balanced`` strategy counts
costs for half. When this was measured, on seven scenarios, the largest
deviation was 1.14 times the gap.

**Flags**, and the mode of a combined heat pump, follow the schedule per step, so they are compared as the set of values
that occur: ``[false]`` is never on, ``[true]`` always. That finds a flag that is
stuck, missing or never set. A count of steps is not stable: equally good
schedules of ``pv_staged_negative_export_near_full_zex`` have an enforcer in two
or in three of the four steps.

**What a golden cannot detect:**

- An error in the objective below 0.5 %, or one in the costs below 0.25 % of the
  objective read as EUR. The objective includes the value of all stored energy, so
  a scenario with a full battery and few steps has a wide tolerance for its small
  costs. To protect a small cost, such as wear, make a scenario in which it
  decides what the battery does. Rule ACC-01 of the validator finds smaller
  errors in the reported costs, and the other rules find errors in the physics.
- A flag that is on in the wrong step. The ARB and PV rules of the validator check
  enforcers, load balancing and on/off commands per step. ``pv_is_curtailed`` has
  only its unit tests for that.

``run_scenario`` uses the solve steps of the real solve loop. It does not check
whether a schedule is allowed; that is what ``tests/validator`` is for.
"""

from __future__ import annotations

from functools import cache
from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict, ValidationError

from mimirheim.__main__ import solve_steps
from mimirheim.config.schema import MimirheimConfig
from mimirheim.core.bundle import DeviceSetpoint, HeatPumpMode, SolveBundle, SolveResult
from tests.solver_internals import call_with_internals
from tests.validator import Case, assert_valid
from tests.validator.engine import STEP_HOURS
from tests.validator.rules.costs import recomputed_costs

# The solver stops within this fraction of the best objective, see
# HighsSolverBackend. Two right answers can differ by this much.
SOLVER_GAP = 5e-3

# The gap in EUR times this is the tolerance on costs. Costs can move a little
# further than the objective, which also counts wear, and in which the balanced
# strategy counts costs for half.
COST_MARGIN = 2.0

# Smallest tolerance, for an objective close to zero.
MIN_TOLERANCE = 1e-4

# The setpoint fields that are flags: true, false, or absent. The mode of a
# combined heat pump is compared in the same way.
FLAGS = [n for n, f in DeviceSetpoint.model_fields.items() if f.annotation == bool | None]
FLAGS.append("mode")
type Flag = bool | HeatPumpMode | None
_FLAG_ORDER: list[Flag] = [None, False, True, "dhw", "sh", "off"]


class Outcome(BaseModel):
    """What a golden scenario must achieve.

    Attributes:
        strategy: As published.
        strategy_degraded: As published.
        solve_status: As published.
        dispatch_suppressed: As published.
        objective_value: As reported by the solver.
        naive_cost_eur: Cost without optimisation, recomputed.
        net_cost_eur: Grid cost of the solved schedule minus the credit for
            stored energy, both recomputed from that schedule.
        flags: The values that each flag of each device takes, in any step,
            under ``device.flag``. A flag that no step has is left out.
    """

    model_config = ConfigDict(extra="forbid")

    strategy: str
    strategy_degraded: bool
    solve_status: str
    dispatch_suppressed: bool
    objective_value: float
    naive_cost_eur: float
    net_cost_eur: float
    flags: dict[str, list[Flag]]

    @classmethod
    def of(cls, case: Case) -> Outcome:
        """Return the outcome of a schedule."""
        costs = recomputed_costs(case)
        result = case.result
        return cls(
            strategy=result.strategy,
            strategy_degraded=result.strategy_degraded,
            solve_status=result.solve_status,
            dispatch_suppressed=result.dispatch_suppressed,
            objective_value=_tidy(result.objective_value),
            naive_cost_eur=_tidy(costs.naive),
            net_cost_eur=_tidy(costs.optimised - costs.credit),
            flags=_flags(result),
        )


def _tidy(value: float) -> float:
    """Round away solver noise. Adding zero turns -0.0 into 0.0."""
    return round(value, 6) + 0.0


def _flags(result: SolveResult) -> dict[str, list[Flag]]:
    values: dict[str, set[Flag]] = {}
    for step in result.schedule:
        for device, setpoint in step.devices.items():
            for flag in FLAGS:
                values.setdefault(f"{device}.{flag}", set()).add(getattr(setpoint, flag))
    return {
        name: sorted(seen, key=_FLAG_ORDER.index)
        for name, seen in sorted(values.items())
        if seen != {None}
    }


def differences(golden: Outcome, actual: Outcome) -> list[str]:
    """Return one line for each way in which ``actual`` deviates from ``golden``."""
    gap = SOLVER_GAP * max(abs(golden.objective_value), abs(actual.objective_value))
    # The objective is in EUR/h, so a step length converts it to EUR.
    cost_tolerance = max(COST_MARGIN * gap * STEP_HOURS, MIN_TOLERANCE)
    tolerances = {
        "objective_value": max(gap, MIN_TOLERANCE),
        "naive_cost_eur": cost_tolerance,
        "net_cost_eur": cost_tolerance,
    }
    found = []
    for field in ("strategy", "strategy_degraded", "solve_status", "dispatch_suppressed"):
        want, got = getattr(golden, field), getattr(actual, field)
        if got != want:
            found.append(f"{field} is {got!r}, golden has {want!r}")
    for field, tolerance in tolerances.items():
        want, got = getattr(golden, field), getattr(actual, field)
        # Written so that a value that is not a number is reported as well.
        if not abs(got - want) <= tolerance:
            found.append(f"{field} is {got:.6f}, golden has {want:.6f}, tolerance {tolerance:.6f}")
    for name in sorted(golden.flags.keys() | actual.flags.keys()):
        want, got = golden.flags.get(name), actual.flags.get(name)
        if got != want:
            found.append(f"flags {name} takes the values {got}, golden has {want}")
    return found


def load_scenario(directory: Path) -> tuple[SolveBundle, MimirheimConfig]:
    """Read the inputs and the household of a scenario."""
    return (
        SolveBundle.model_validate_json((directory / "input.json").read_text()),
        MimirheimConfig.model_validate(yaml.safe_load((directory / "config.yaml").read_text())),
    )


def run_scenario(directory: Path) -> Case:
    """Run a scenario through the steps of the solve loop.

    Returns:
        The schedule as it would be published. ``Case.solved`` holds the
        result before the gain threshold.
    """
    bundle, config = load_scenario(directory)
    steps: list[tuple[SolveBundle, SolveResult]] = []

    def run() -> SolveResult:
        steps.extend(solve_steps(bundle, config))
        return steps[-1][1]

    published, internals = call_with_internals(run)
    clipped, solved = steps[0]
    return Case(
        config=config, bundle=clipped, result=published, internals=internals, solved=solved
    )


@cache
def solved_scenario(directory: Path) -> Case:
    """Return ``run_scenario``, solving each scenario once per test process."""
    return run_scenario(directory)


def update_golden(path: Path, case: Case) -> None:
    """Write the outcome of ``case`` to ``path``, unless the file there still holds.

    Rewriting a file that is within tolerance would let small deviations add up.

    Raises:
        AssertionError: If the schedule breaks a rule of the validator.
    """
    assert_valid(case)
    actual = Outcome.of(case)
    if path.exists():
        try:
            if not differences(Outcome.model_validate_json(path.read_text()), actual):
                return
        except ValidationError:
            pass  # Another format, so it is replaced.
    path.write_text(actual.model_dump_json(indent=2) + "\n")
