"""The parts of the validator that every rule module shares.

Holds the case under validation, the rule registry and the two entry points
``validate`` and ``assert_valid``. It contains no rules; those are in
``tests/validator/rules``.
"""

from __future__ import annotations

import importlib
import pkgutil
from collections.abc import Callable, Collection, Iterator, Mapping, Sequence
from dataclasses import dataclass, field

from mimirheim.config.schema import MimirheimConfig
from mimirheim.core.bundle import DeviceSetpoint, SolveBundle, SolveResult

# Allowed deviation in kW and kWh. The solver meets its constraints to about
# 1e-6 each, and a rule can add up several. 1e-4 kW is 0.1 W, the resolution of
# the debug dumps and far below what a meter shows.
TOLERANCE = 1e-4

# Duration of one step in hours. The horizon varies, the step length does not.
STEP_HOURS = 0.25


@dataclass(frozen=True)
class Case:
    """One schedule and everything it is checked against.

    Attributes:
        config: The configured household.
        bundle: The inputs of the solve.
        result: The schedule: solved, idled, or after arbitration.
        internals: Solver values that are not published, for rules that cannot
            be checked without them. The key is the device name and a quantity
            that the rule module defines; the value has one number per step.
        solved: The result before it was idled. An idle schedule still reports
            the costs of that solve, so ACC-01 needs it.
    """

    config: MimirheimConfig
    bundle: SolveBundle
    result: SolveResult
    internals: Mapping[tuple[str, str], Sequence[float]] = field(default_factory=dict)
    solved: SolveResult | None = None

    def setpoints(self, device: str) -> Iterator[tuple[int, DeviceSetpoint]]:
        """Yield step index and setpoint of a device, for the steps that have it.

        BAL-02 reports the steps that lack it, so other rules can skip them.
        """
        for t, step in enumerate(self.result.schedule):
            if device in step.devices:
                yield t, step.devices[device]

    def internal(self, device: str, quantity: str) -> Sequence[float]:
        """Return the unpublished values of a device, one per step.

        Raises:
            LookupError: If the caller did not pass them. A rule that skipped
                its check instead would look as if it had passed.
        """
        try:
            return self.internals[device, quantity]
        except KeyError:
            raise LookupError(
                f"This rule needs the unpublished values {quantity!r} of {device!r}. "
                "Pass them in Case.internals."
            ) from None


@dataclass(frozen=True)
class Finding:
    """What a rule found wrong. ``step`` or ``device`` is None if it concerns no single one."""

    message: str
    step: int | None = None
    device: str | None = None


@dataclass(frozen=True)
class Violation:
    """A finding together with the ID of the rule that made it."""

    rule: str
    step: int | None
    device: str | None
    message: str

    def __str__(self) -> str:
        """Return one line with the rule, the place and the message."""
        place = [f"step {self.step}"] if self.step is not None else []
        place += [self.device] if self.device is not None else []
        return f"{self.rule} [{', '.join(place) or 'schedule'}]: {self.message}"


class KnownFault(Exception):
    """Only rules that are known to be broken today are violated.

    Used with ``pytest.mark.xfail(strict=True, raises=KnownFault)``. It is not
    an ``AssertionError``, so that marker does not accept any other failure.
    """


type Check = Callable[[Case], Iterator[Finding]]

_rules: dict[str, Check] = {}


def rule(rule_id: str) -> Callable[[Check], Check]:
    """Register the decorated function as the check of ``rule_id``."""

    def register(check: Check) -> Check:
        if rule_id in _rules:
            raise ValueError(f"Rule {rule_id} is defined twice.")
        _rules[rule_id] = check
        return check

    return register


def _load_rules() -> dict[str, Check]:
    """Import every module in ``tests/validator/rules`` and return all rules."""
    package = importlib.import_module("tests.validator.rules")
    for module in pkgutil.iter_modules(package.__path__):
        importlib.import_module(f"{package.__name__}.{module.name}")
    return _rules


def rule_ids() -> list[str]:
    """Return the IDs of all rules, sorted."""
    return sorted(_load_rules())


def validate(case: Case, *, skip: Collection[str] = ()) -> list[Violation]:
    """Check a schedule against every rule and return what it breaks.

    Args:
        case: The schedule with its household and inputs.
        skip: Rule groups to leave out, such as ``ACC``.

    Returns:
        All violations, in order of rule ID. Empty when the schedule is valid.
    """
    return [
        Violation(rule_id, finding.step, finding.device, finding.message)
        for rule_id, check in sorted(_load_rules().items())
        if rule_id.split("-")[0] not in skip
        for finding in check(case)
    ]


def assert_valid(case: Case, *, known_faults: Collection[str] = ()) -> None:
    """Fail when a schedule breaks a rule.

    Args:
        case: The schedule with its household and inputs.
        known_faults: IDs of rules that this schedule breaks because of a
            recorded fault.

    Raises:
        AssertionError: If any rule outside ``known_faults`` is broken.
        KnownFault: If only rules in ``known_faults`` are broken.
    """
    violations = validate(case)
    if not violations:
        return
    shown = "\n".join(str(v) for v in violations[:20])
    message = f"{len(violations)} rule violations, the first of which are:\n{shown}"
    if all(v.rule in known_faults for v in violations):
        raise KnownFault(message)
    raise AssertionError(message)
