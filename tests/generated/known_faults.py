"""The faults that generated households run into today, in one place.

``KNOWN_FAULTS`` lists each fault that has a ticket and is not fixed yet: which
households can have it, and which rules they may then break. Every other
violation in the same household is still reported.

Each entry names a seed that shows its fault. When that household breaks none
of the rules any more, ``test_known_fault_is_still_there`` fails. If the fault
is fixed, remove the entry; nothing else refers to it. If the generator changed,
the seed gives another household. To find a new one, empty the list and run
many seeds.

Ticket 54 (one minimum run heats a tank by more than its range) needs no entry.
It leaves a house without a schedule when no schedule exists, and such a house
is never generated: the tank range is drawn around the temperatures of the plan.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from tests.generated.households import Household


@dataclass(frozen=True)
class KnownFault:
    """A recorded fault.

    Attributes:
        ticket: Number of the ticket that will fix it.
        what: What goes wrong.
        rules: The rules that a household with this fault may break. BAL-02
            stands for a household without a schedule.
        applies: Whether a household can have the fault. Taken as narrowly as
            the inputs allow, so that a new fault does not hide behind it.
        seed: A household that shows the fault.
    """

    ticket: int
    what: str
    rules: frozenset[str]
    applies: Callable[[Household], bool]
    seed: int


def excused_rules(household: Household) -> set[str]:
    """Return the rules that a household may break because of a known fault."""
    return {rule for fault in KNOWN_FAULTS if fault.applies(household) for rule in fault.rules}


def _empty_storage_without_import(household: Household) -> bool:
    """Return whether nothing may be imported while a battery or car is at its minimum."""
    config, bundle = household.config, household.bundle
    if 0.0 not in (config.grid.import_limit_kw, config.constraints.max_import_kw):
        return False
    return any(
        bundle.battery_inputs[name].soc_kwh == battery.min_soc_kwh
        for name, battery in config.batteries.items()
    ) or any(
        bundle.ev_inputs[name].available and bundle.ev_inputs[name].soc_kwh == car.min_soc_kwh
        for name, car in config.ev_chargers.items()
    )


KNOWN_FAULTS = (
    KnownFault(
        ticket=58,
        what="CBC wrongly proves that there is no schedule for an empty battery or car without import",
        rules=frozenset({"BAL-02"}),
        applies=_empty_storage_without_import,
        seed=4262,
    ),
)

# Ticket 60: CBC can report an optimum that is more than 0.5 percent off. In
# these households a battery with panels and an equivalent hybrid inverter then
# get different objectives. That check is expected to fail for them, and fails
# the run when it passes. The first is always solved.
GAP_SEEDS = (329, 376, 401)
