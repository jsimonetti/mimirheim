"""How a measured quantity may move with respect to its allowed range.

Used for tank and room temperatures and for the charge of a hybrid inverter.
Restated from decision 1 of the spec: a state that is outside its range at the
start of the horizon must return to it as fast as the device can. Holds no rules.
"""

from tests.validator.engine import TOLERANCE, Case


def outside_range(
    before: float,
    after: float,
    low: float,
    high: float,
    *,
    fastest_up: float,
    fastest_down: float,
    started_outside: bool,
    tolerance: float = TOLERANCE,
) -> str | None:
    """Return what is wrong with a step from ``before`` to ``after``, or None.

    A quantity inside its range stays inside. One outside it moves back as far
    as the device can move it in one step, or as far as is needed to be inside.

    A device can be too weak for that: a tank may cool faster than it can be
    heated, or a warm house may get warmer without any heating. Its best is then
    a step away from the range, or out of it again, and that is accepted only
    if the quantity started the horizon outside.

    Args:
        before: Value at the start of the step.
        after: Value at the end of the step.
        low: Lower end of the range.
        high: Upper end of the range.
        fastest_up: Highest value that the device can reach in this step.
        fastest_down: Lowest value that the device can reach in this step.
        started_outside: Whether the value was outside its range at the start of
            the horizon.
        tolerance: Allowed deviation.
    """
    if after < low - tolerance:
        bound, was_outside = low, before < low - tolerance
        did_its_best = after >= fastest_up - tolerance
    elif after > high + tolerance:
        bound, was_outside = high, before > high + tolerance
        did_its_best = after <= fastest_down + tolerance
    else:
        return None
    if started_outside and did_its_best:
        return None
    if was_outside:
        return f"{after:.4f} does not return towards {bound:g} as fast as it can"
    return f"{after:.4f} passes {bound:g}"


def spare_kw(case: Case, t: int, direction: str) -> float:
    """Return how much more the house could import or export in a step.

    Recovery as fast as the device can is not possible when the connection is
    full. A device then gets what is left, and no more is asked of it.
    """
    grid, caps, step = case.config.grid, case.config.constraints, case.result.schedule[t]
    if direction == "import":
        limit, cap, used = grid.import_limit_kw, caps.max_import_kw, step.grid_import_kw
        opposite = step.grid_export_kw
    else:
        limit, cap, used = grid.export_limit_kw, caps.max_export_kw, step.grid_export_kw
        opposite = step.grid_import_kw
    return (limit if cap is None else min(limit, cap)) - used + opposite
