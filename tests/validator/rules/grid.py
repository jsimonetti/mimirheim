"""Rules for the grid connection: GRID-01 to GRID-04, and POST-01.

An idle schedule is not solved but computed afterwards, so a fault in it has
another cause. The same four checks then report under POST-01 instead of under
their own IDs. ``SolveResult.dispatch_suppressed`` marks an idle schedule.

Loads and panels can need more than a limit, and nothing can change that. GRID-02 and
GRID-04 accept such an excess in a solved schedule only as far as it is unavoidable,
see ``_above``. An idle schedule may never be above a limit.
"""

from collections.abc import Callable, Iterator

from tests.validator.connection import unavoidable_kw, what_could_help
from tests.validator.engine import TOLERANCE, Case, Finding, rule

_CHECKS: list[tuple[str, Callable[[Case], Iterator[Finding]]]] = []


def _grid_rule(rule_id: str) -> Callable[[Callable[[Case], Iterator[Finding]]], None]:
    """Register a check under its own ID for solved schedules, and for POST-01."""

    def register(check: Callable[[Case], Iterator[Finding]]) -> None:
        _CHECKS.append((rule_id, check))

        @rule(rule_id)
        def solved_only(case: Case) -> Iterator[Finding]:
            if not case.result.dispatch_suppressed:
                yield from check(case)

    return register


def _above(case: Case, import_limit: float | None, export_limit: float | None, name: str) -> Iterator[Finding]:
    """Yield a finding for each flow above its limit. None means no limit.

    Accepted is a flow that devices without a choice need in that step, and no more
    than they need, while no other device could have made it smaller.
    """
    for t, step in enumerate(case.result.schedule):
        for direction, kw, limit in (
            ("import", step.grid_import_kw, import_limit),
            ("export", step.grid_export_kw, export_limit),
        ):
            if limit is None or kw <= limit + TOLERANCE:
                continue
            problem = f"{direction} of {kw:.4f} kW is above the {name} of {limit} kW"
            needed = unavoidable_kw(case, t, direction)
            if case.result.dispatch_suppressed or needed <= limit + TOLERANCE:
                yield Finding(problem, t)
            elif kw > needed + TOLERANCE:
                yield Finding(f"{problem}, and only {needed:.4f} kW has to flow", t)
            elif help_ := what_could_help(case, t, direction, kw - limit):
                yield Finding(f"{problem}, though {help_}", t)


@_grid_rule("GRID-01")
def flows_are_not_negative(case: Case) -> Iterator[Finding]:
    """Import and export are magnitudes; the direction is in the field name."""
    for t, step in enumerate(case.result.schedule):
        for direction, kw in (("import", step.grid_import_kw), ("export", step.grid_export_kw)):
            if kw < -TOLERANCE:
                yield Finding(f"{direction} is {kw:.4f} kW", t)


@_grid_rule("GRID-02")
def flows_stay_within_the_connection(case: Case) -> Iterator[Finding]:
    """The connection carries at most ``grid.import_limit_kw`` and ``export_limit_kw``."""
    grid = case.config.grid
    yield from _above(case, grid.import_limit_kw, grid.export_limit_kw, "connection limit")


@_grid_rule("GRID-03")
def one_direction_per_step(case: Case) -> Iterator[Finding]:
    """A connection cannot import and export at the same time."""
    for t, step in enumerate(case.result.schedule):
        if min(step.grid_import_kw, step.grid_export_kw) > TOLERANCE:
            yield Finding(
                f"imports {step.grid_import_kw:.4f} kW and exports {step.grid_export_kw:.4f} kW", t
            )


@_grid_rule("GRID-04")
def flows_stay_within_the_configured_caps(case: Case) -> Iterator[Finding]:
    """``constraints.max_import_kw`` and ``max_export_kw`` are hard, for every strategy."""
    caps = case.config.constraints
    yield from _above(case, caps.max_import_kw, caps.max_export_kw, "configured cap")


@rule("POST-01")
def idle_schedule_obeys_the_grid_rules(case: Case) -> Iterator[Finding]:
    """An idle schedule is published and executed like a solved one."""
    if case.result.dispatch_suppressed:
        for rule_id, check in _CHECKS:
            for finding in check(case):
                yield Finding(f"idle schedule breaks {rule_id}: {finding.message}", finding.step)
