"""How a measured quantity may move with respect to its allowed range.

Used for tank and room temperatures and for the charge of a hybrid inverter.
Restated from decision 1 of the spec: a state that is outside its range at the
start of the horizon must return to it. Holds no rules.
"""

from tests.validator.engine import TOLERANCE


def outside_range(
    before: float,
    after: float,
    low: float,
    high: float,
    *,
    at_rest: float | None = None,
    tolerance: float = TOLERANCE,
) -> str | None:
    """Return what is wrong with a step from ``before`` to ``after``, or None.

    A quantity inside its range stays inside. One outside it moves towards it
    in every step until it is inside.

    A heater can only raise a temperature, so it cannot always do that: a tank
    may cool faster than it can be heated, or be too hot and hardly cool. With
    ``at_rest`` it is enough that the heater is on below the range, and off
    above it.

    Args:
        before: Value at the start of the step.
        after: Value at the end of the step.
        low: Lower end of the range.
        high: Upper end of the range.
        at_rest: For a device that can only raise the value: what the value
            would be at the end of the step if the device were off.
        tolerance: Allowed deviation.
    """
    if after < low - tolerance:
        bound, was_outside = low, before < low - tolerance
        returns = after > before + tolerance
        does_its_best = at_rest is not None and after > at_rest + tolerance
    elif after > high + tolerance:
        bound, was_outside = high, before > high + tolerance
        returns = after < before - tolerance
        does_its_best = at_rest is not None and after <= at_rest + tolerance
    else:
        return None
    if not was_outside:
        return f"{after:.4f} passes {bound:g}"
    if returns or does_its_best:
        return None
    return f"{after:.4f} does not return towards {bound:g}"
