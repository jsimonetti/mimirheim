"""The faults that generated households run into today, in one place.

``KNOWN_FAULTS`` lists each fault that has a ticket and is not fixed yet: which
households can have it, and which rules they may then break. Every other
violation in the same household is still reported.

Each entry names a seed that shows its fault. When that household breaks none
of the rules any more, ``test_known_fault_is_still_there`` fails. Then:

- If the fault is fixed, remove the entry. Nothing else refers to it.
- If the generator changed, the seed gives another household. Take a seed that
  shows the fault from ``uv run pytest tests/generated -k show --seeds 0:3000``.

``without_cbc_fault`` is the workaround for ticket 39, which can hit any
household and break any rule. It has a test of the same kind.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import timedelta
from typing import Any
from unittest.mock import patch

from mimirheim.core.solver_backend import CBCSolverBackend
from tests.generated.households import Household


@dataclass(frozen=True)
class KnownFault:
    """A recorded fault.

    Attributes:
        ticket: Number of the ticket that will fix it.
        what: What goes wrong.
        rules: The rules that a household with this fault may break.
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


# --- Which households can have which fault ------------------------------------


def _staged_with_building(household: Household) -> bool:
    return any(
        hp.stages is not None and hp.building_thermal is not None
        for hp in household.config.space_heating_hps.values()
    )


def _heat_pump_without_demand(household: Household) -> bool:
    return any(
        hp.building_thermal is None
        and household.bundle.space_heating_inputs[name].heat_needed_kwh == 0
        for name, hp in household.config.space_heating_hps.items()
    )


def _combi_without_demand(household: Household) -> bool:
    return any(
        combi.building_thermal is None
        and household.bundle.combi_hp_inputs[name].heat_needed_kwh == 0
        for name, combi in household.config.combi_heat_pumps.items()
    )


def _boiler_with_minimum_run(household: Household) -> bool:
    return any(b.min_run_steps > 1 for b in household.config.thermal_boilers.values())


def _heat_pump_that_starts_late(household: Household) -> bool:
    """Return whether the plan starts a heat pump too late for a complete run."""
    steps = len(household.plan.result.schedule)
    heat_pumps = household.config.space_heating_hps | household.config.combi_heat_pumps
    for name, config in heat_pumps.items():
        on = [setpoint.kw < 0 for _, setpoint in household.plan.setpoints(name)]
        for t in range(max(0, steps - config.min_run_steps + 1), steps):
            if on[t] and not on[t - 1]:
                return True
    return False


def _window_opens_within_a_step(household: Household) -> bool:
    now = household.bundle.solve_time_utc
    return any(
        window.earliest > now and (window.earliest - now) % timedelta(minutes=15)
        for window in household.bundle.deferrable_windows.values()
    )


def _car_almost_full_with_minimum(household: Household) -> bool:
    """Return whether a car must fill up, and lacks less than one step at minimum power."""
    for name, car in household.config.ev_chargers.items():
        state = household.bundle.ev_inputs[name]
        if state.target_soc_kwh is None or car.min_charge_kw is None:
            continue
        missing_kwh = car.capacity_kwh - state.soc_kwh
        if state.target_soc_kwh == car.capacity_kwh and 0 < missing_kwh < car.min_charge_kw / 4:
            return True
    return False


def _two_cars_one_with_a_single_minimum(household: Household) -> bool:
    cars = household.config.ev_chargers.values()
    return len(cars) > 1 and any(
        car.discharge_segments and (car.min_charge_kw is None) != (car.min_discharge_kw is None)
        for car in cars
    )


def _two_cars_one_without_v2h(household: Household) -> bool:
    v2h = [bool(car.discharge_segments) for car in household.config.ev_chargers.values()]
    return any(v2h) and not all(v2h)


KNOWN_FAULTS = (
    KnownFault(
        ticket=9,
        what="a staged heat pump with a building model ignores its stages and minimum run",
        rules=frozenset({"SH-02", "SH-03", "BTM-01"}),
        applies=_staged_with_building,
        seed=43,
    ),
    KnownFault(
        ticket=9,
        what="a heat pump without heat demand runs, and then ignores its limits",
        rules=frozenset({"SH-01", "SH-02", "SH-03"}),
        applies=_heat_pump_without_demand,
        seed=33,
    ),
    KnownFault(
        ticket=10,
        what="a boiler that starts in the first step ignores its minimum run",
        rules=frozenset({"TB-03"}),
        applies=_boiler_with_minimum_run,
        seed=6,
    ),
    KnownFault(
        ticket=10,
        what="a heat pump may not start in the last steps, which can leave no schedule",
        rules=frozenset({"BAL-02"}),
        applies=_heat_pump_that_starts_late,
        seed=931,
    ),
    KnownFault(
        ticket=42,
        what="an appliance starts before its window, if that opens within a step",
        rules=frozenset({"DL-02"}),
        applies=_window_opens_within_a_step,
        seed=137,
    ),
    KnownFault(
        ticket=43,
        what="a combined heat pump heats the house without heat demand",
        rules=frozenset({"CHP-02"}),
        applies=_combi_without_demand,
        seed=101,
    ),
    KnownFault(
        ticket=44,
        what="no schedule for a car that lacks less than one step at minimum power",
        # EV-04 too, because that rule asks for the impossible until the ticket
        # is done. The plan of such a household breaks it.
        rules=frozenset({"BAL-02", "EV-04"}),
        applies=_car_almost_full_with_minimum,
        seed=982,
    ),
    KnownFault(
        ticket=45,
        what="a V2H car with one minimum power cannot rest beside another car",
        rules=frozenset({"BAL-02"}),
        applies=_two_cars_one_with_a_single_minimum,
        seed=0,
    ),
    KnownFault(
        ticket=46,
        what="a car without V2H charges while another car discharges",
        rules=frozenset({"EV-06"}),
        applies=_two_cars_one_without_v2h,
        seed=321,
    ),
)


@contextmanager
def without_cbc_fault() -> Iterator[None]:
    """Turn off CBC's preprocessing, which returns impossible or expensive answers.

    Remove this once ticket 39 is done.
    """
    original = CBCSolverBackend.__init__

    def without_preprocessing(self: Any, *args: Any, **kwargs: Any) -> None:
        original(self, *args, **kwargs)
        self._m.preprocess = 0

    with patch.object(CBCSolverBackend, "__init__", without_preprocessing):
        yield
