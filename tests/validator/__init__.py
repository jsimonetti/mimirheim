"""Independent check of a solved schedule against the household it was made for.

The validator restates the physical rules of the spec and checks a finished
schedule against them. It shares no code with the solver model or the device
classes, so a mistake there cannot hide itself here. Of ``mimirheim`` it reads
only the configuration schema and the input and result models. The rule
``validator-independent`` in ``scripts/import_boundaries.py`` enforces that.

Usage::

    case = Case(config=config, bundle=bundle, result=build_and_solve(bundle, config))
    assert_valid(case)

To add rules, add a module to ``tests/validator/rules``. It is found by itself,
so no existing file changes. A rule is a generator that yields a ``Finding``
for each thing that is wrong::

    @rule("PV-01")
    def output_within_forecast(case: Case) -> Iterator[Finding]:
        ...
        yield Finding("...", step=t, device=name)

Rules that need solver values which are not published read them with
``Case.internal``. The caller passes them in ``Case.internals``; the values of
a solved household come from ``tests/solver_internals.py``.

Each rule needs a test that shows it fail, see ``tests/validator_support.py``.

What this package does not do:
- It does not run the solver or change a schedule.
- It does not judge whether a schedule is optimal, only whether it is allowed.
"""

from tests.validator.engine import (
    TOLERANCE,
    Case,
    Finding,
    KnownFault,
    Violation,
    assert_valid,
    rule,
    rule_ids,
    validate,
)

__all__ = [
    "TOLERANCE",
    "Case",
    "Finding",
    "KnownFault",
    "Violation",
    "assert_valid",
    "rule",
    "rule_ids",
    "validate",
]
