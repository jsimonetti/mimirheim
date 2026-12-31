"""Tests for the HI rules of the validator.

Every rule is shown to fail on a schedule that breaks only that rule. The
schedules are written by hand, so these tests do not depend on the solver. The
last tests validate solved schedules, to show that the rules accept what the
solver is meant to produce.

The hand-written inverter converts between AC and DC at 0.8. Its battery is
10 kWh with 1.0 kWh as its minimum, takes and gives at most 4 kW, stores 0.9 of
what it takes and loses 1 kWh for every 0.8 kWh it gives. The panels give 6 kW.
"""

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import pytest

from tests.validator import Case, assert_valid
from tests.validator_support import (
    assert_breaks,
    bundle,
    check,
    household,
    idle_version,
    schedule,
    solve,
)

_INVERTER = {
    "capacity_kwh": 10.0,
    "min_soc_kwh": 1.0,
    "max_charge_kw": 4.0,
    "max_discharge_kw": 4.0,
    "battery_charge_efficiency": 0.9,
    "battery_discharge_efficiency": 0.8,
    "inverter_efficiency": 0.8,
    "max_pv_kw": 6.0,
}


@dataclass
class _Step:
    """What the inverter does in one step: DC flows and AC power in kW, change in kWh."""

    pv: float = 0.0
    charge: float = 0.0
    discharge: float = 0.0
    ac: float = 0.0
    change: float = 0.0


# Panels feed the house and the battery: (5 - 1) * 0.8 = 3.2 kW, and 1 * 0.9 / 4 kWh.
_SUN = _Step(pv=5.0, charge=1.0, ac=3.2, change=0.225)
# The grid charges the battery with 2.5 * 0.8 = 2 kW.
_GRID = _Step(charge=2.0, ac=-2.5, change=0.45)
# The battery feeds the house with 2 * 0.8 = 1.6 kW and loses 2 / 0.8 / 4 kWh.
_EVENING = _Step(discharge=2.0, ac=1.6, change=-0.625)
_REST = _Step()


def _case(
    *steps: _Step,
    start: float = 5.0,
    forecast: float = 6.0,
    suppressed: bool = False,
    charge_known: bool = True,
    **fields: float,
) -> Case:
    """The inverter as the only device, with the grid taking or giving its AC power."""
    ac = [step.ac for step in steps]
    soc = [start + sum(s.change for s in steps[: t + 1]) for t in range(len(steps))]
    state = {"soc_kwh": start, "pv_forecast_kw": [forecast] * len(steps)}
    return Case(
        config=household(hybrid_inverters={"inv": _INVERTER | fields}),
        bundle=bundle(len(steps), hybrid_inverter_inputs={"inv": state}),
        result=schedule(
            [-kw for kw in ac],
            {"inv": ("hybrid_inverter", ac, soc if charge_known else None)},
            dispatch_suppressed=suppressed,
        ),
        internals={
            ("inv", "pv_kw"): [s.pv for s in steps],
            ("inv", "charge_kw"): [s.charge for s in steps],
            ("inv", "discharge_kw"): [s.discharge for s in steps],
        },
    )


def test_a_correct_inverter_schedule_has_no_violations() -> None:
    assert check(_case(_SUN, _GRID, _EVENING, _REST)) == []


@pytest.mark.parametrize(
    "step",
    [
        _Step(pv=5.0, charge=1.0, ac=3.3, change=0.225),  # gives more than it has
        _Step(pv=5.0, charge=1.0, ac=4.0, change=0.225),  # converts without a loss
        _Step(charge=2.0, ac=-2.0, change=0.45),
        _Step(charge=2.0, change=0.45),  # charges from nothing
        _Step(pv=5.0),  # power that goes nowhere
        _Step(ac=-1.0),  # takes from the grid and gives back less in one step
    ],
)
def test_hi_01_dc_bus_does_not_balance(step: _Step) -> None:
    assert_breaks(_case(_SUN, step), "HI-01", step=1, device="inv")


def test_hi_01_uses_more_sun_than_forecast() -> None:
    assert check(_case(_SUN, _SUN, forecast=5.0)) == []
    assert_breaks(_case(_REST, _SUN, forecast=4.9), "HI-01", step=1, device="inv")
    # A forecast above the peak power of the panels does not count.
    seven = _Step(pv=7.0, ac=5.6)
    assert_breaks(_case(_REST, seven, forecast=8.0), "HI-01", step=1, device="inv")


@pytest.mark.parametrize(("start", "step"), [(1.7, _EVENING), (9.4, _GRID)])
def test_hi_02_charge_leaves_its_range(start: float, step: _Step) -> None:
    assert check(_case(step, _REST, start=start)) == []
    assert_breaks(_case(step, step, start=start), "HI-02", step=1, device="inv")


def test_hi_02_a_battery_outside_its_range_must_recover() -> None:
    # 4 kW at the DC bus stores 0.9 kWh in a step.
    full = _Step(charge=4.0, ac=-5.0, change=0.9)
    assert check(_case(full, _GRID, _REST, start=0.0)) == []
    assert_breaks(_case(_GRID, full, start=0.0), "HI-02", step=0, device="inv")
    assert_breaks(_case(_REST, full, start=0.2), "HI-02", step=0, device="inv")


@pytest.mark.parametrize(
    "step",
    [
        _Step(charge=2.0, ac=-2.5, change=0.5),  # stores without a loss
        _Step(discharge=2.0, ac=1.6, change=-0.5),
        _Step(change=0.1),  # charges at rest
        _Step(charge=2.0, discharge=2.0, change=0.45 - 0.625),  # both at once
    ],
)
def test_hi_03_charge_does_not_follow_power(step: _Step) -> None:
    assert_breaks(_case(_SUN, step), "HI-03", step=1, device="inv")


def test_hi_03_state_of_charge_is_missing() -> None:
    case = _case(_SUN, _SUN)
    case.result.schedule[1].devices["inv"].soc_kwh = None
    assert_breaks(case, "HI-03", step=1, device="inv")


@pytest.mark.parametrize(
    ("within", "above"),
    [
        (  # charges with more than 4 kW, or 5 kW on the AC side
            _Step(charge=4.0, ac=-5.0, change=0.9),
            _Step(charge=4.08, ac=-5.1, change=0.918),
        ),
        (  # discharges with more than 4 kW
            _Step(discharge=4.0, ac=3.2, change=-1.25),
            _Step(discharge=4.08, ac=3.264, change=-1.275),
        ),
        (  # gives more than panels and battery can together
            _Step(pv=6.0, discharge=4.0, ac=8.0, change=-1.25),
            _Step(pv=6.0, discharge=4.08, ac=8.064, change=-1.275),
        ),
    ],
)
def test_hi_04_power_above_the_limits_of_the_inverter(within: _Step, above: _Step) -> None:
    assert check(_case(_REST, within)) == []
    assert_breaks(_case(_REST, above), "HI-04", step=1, device="inv")


_CHARGE_TAPER = {"reduce_charge_above_soc_kwh": 8.0, "reduce_charge_min_kw": 1.0}
_DISCHARGE_TAPER = {"reduce_discharge_below_soc_kwh": 3.0, "reduce_discharge_min_kw": 1.0}


def _charging(kw: float) -> _Step:
    """The panels charge the battery with ``kw`` at the DC bus, and nothing reaches the house."""
    return _Step(pv=kw, charge=kw, change=kw * 0.9 / 4)


def _discharging(kw: float) -> _Step:
    return _Step(discharge=kw, ac=kw * 0.8, change=-kw / 0.8 / 4)


@pytest.mark.parametrize(
    ("start", "allowed", "above", "taper"),
    [
        (9.0, _charging(2.5), _charging(2.6), _CHARGE_TAPER),  # halfway between 4 kW and 1 kW
        (2.0, _discharging(2.5), _discharging(2.6), _DISCHARGE_TAPER),
    ],
)
def test_hi_05_derated_power(
    start: float, allowed: _Step, above: _Step, taper: dict[str, float]
) -> None:
    assert check(_case(allowed, start=start, **taper)) == []
    assert_breaks(_case(above, start=start, **taper), "HI-05", step=0, device="inv")


def test_hi_05_uses_the_charge_at_the_start_of_the_step() -> None:
    # 4 kW is allowed at 8.0 kWh. That stores 0.9 kWh, and 2.65 kW is left at 8.9 kWh.
    assert check(_case(_charging(4.0), _charging(2.65), start=8.0, **_CHARGE_TAPER)) == []
    case = _case(_charging(4.0), _charging(2.7), start=8.0, **_CHARGE_TAPER)
    assert_breaks(case, "HI-05", step=1, device="inv")


def test_hi_05_does_not_limit_the_panels_or_the_other_direction() -> None:
    house = _Step(pv=6.0, ac=4.8)
    assert check(_case(house, _discharging(4.0), start=9.8, **_CHARGE_TAPER)) == []
    assert check(_case(house, _charging(4.0), start=1.2, **_DISCHARGE_TAPER)) == []


@pytest.mark.parametrize(
    ("field", "run", "other"),
    [
        ("min_charge_kw", _charging, _discharging),
        ("min_discharge_kw", _discharging, _charging),
    ],
)
def test_hi_06_battery_runs_below_its_minimum_power(
    field: str, run: Callable[[float], _Step], other: Callable[[float], _Step]
) -> None:
    # At rest, at the minimum, and in the direction that has no minimum.
    assert check(_case(_REST, run(1.0), other(0.9), **{field: 1.0})) == []
    assert_breaks(_case(_REST, run(0.9), **{field: 1.0}), "HI-06", step=1, device="inv")


def test_hi_06_applies_to_the_battery_and_not_to_ac_power() -> None:
    fields = {"min_charge_kw": 1.0, "min_discharge_kw": 1.0}
    # Panels alone may give the house less than the minimum.
    assert check(_case(_Step(pv=0.5, ac=0.4), **fields)) == []
    # 3.2 kW to the house, of which the battery gives only 0.5 kW at the DC bus.
    little = _Step(pv=3.5, discharge=0.5, ac=3.2, change=-0.5 / 0.8 / 4)
    assert_breaks(_case(_REST, little, **fields), "HI-06", step=1, device="inv")


def test_an_idle_inverter_delivers_what_its_panels_give() -> None:
    """The unpublished values are those of the solved schedule, so they do not count."""
    # The panels can give 6 kW, which is 4.8 kW after the inverter.
    idle = _Step(pv=5.0, charge=1.0, ac=4.8)
    assert check(_case(idle, idle, suppressed=True)) == []


@pytest.mark.parametrize("ac", [0.0, 4.7, 4.9, -1.0])
def test_hi_01_an_idle_inverter_does_something_else(ac: float) -> None:
    case = _case(_Step(ac=4.8), _Step(ac=ac), suppressed=True)
    assert_breaks(case, "HI-01", step=1, device="inv")


def test_hi_03_an_idle_inverter_has_no_charge_in_the_schedule() -> None:
    case = _case(_Step(ac=4.8), suppressed=True, charge_known=False)
    assert_breaks(case, "HI-03", step=0, device="inv")


@pytest.mark.parametrize("change", [0.45, -0.45])
def test_hi_03_an_idle_inverter_publishes_a_charge_that_moves(change: float) -> None:
    """All that the panels give goes to the house, so the battery neither gains nor loses."""
    case = _case(_Step(ac=4.8), _Step(ac=4.8, change=change), suppressed=True)
    assert_breaks(case, "HI-03", step=1, device="inv")


# --- Solved schedules -------------------------------------------------------

_PRICES = [0.30, 0.10, 0.05, 0.12, 0.40, 0.35, 0.08, 0.05, 0.30, 0.45, 0.20, 0.15]
_SOLVED: dict[str, dict[str, Any]] = {
    "plain": {},
    "derated": {
        "reduce_charge_above_soc_kwh": 6.0,
        "reduce_charge_min_kw": 1.0,
        "reduce_discharge_below_soc_kwh": 4.0,
        "reduce_discharge_min_kw": 1.0,
    },
    "minimum-power": {"min_charge_kw": 1.5, "min_discharge_kw": 1.0},
    "minimum-charge": {"min_charge_kw": 1.5},
    "minimum-discharge": {"min_discharge_kw": 1.0},
}
_SOLVED["derated-minimum-power"] = _SOLVED["derated"] | _SOLVED["minimum-power"]


@pytest.mark.parametrize("strategy", ["minimize_cost", "minimize_consumption", "balanced"])
@pytest.mark.parametrize("fields", _SOLVED.values(), ids=_SOLVED)
def test_solved_inverter_schedules_are_valid(fields: dict[str, Any], strategy: str) -> None:
    forecast = [0.0, 0.0, 1.0, 2.0, 4.0, 7.0, 5.0, 3.0, 1.0, 0.0, 0.0, -0.1]
    state = {"soc_kwh": 3.0, "pv_forecast_kw": forecast}
    config = household(
        static_loads={"house": {}},
        hybrid_inverters={"inv": _INVERTER | fields},
        solver={"threads": 1},
    )
    inputs = bundle(
        len(_PRICES),
        load=1.0,
        prices=_PRICES,
        export_prices=[p - 0.02 for p in _PRICES],
        strategy=strategy,
        hybrid_inverter_inputs={"inv": state},
    )
    case = solve(config, inputs)
    # An inverter that only passes on solar power would not test its battery.
    assert max(case.internal("inv", "charge_kw")) > 1.0
    assert max(case.internal("inv", "discharge_kw")) > 0.5
    assert_valid(case)
    assert_valid(idle_version(case))
