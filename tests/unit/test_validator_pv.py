"""Tests for the PV rules and the static load rule of the validator.

Every rule is shown to fail on a schedule that breaks only that rule. The
schedules are written by hand, so these tests do not depend on the solver. The
last tests validate solved schedules, to show that the rules accept what the
solver is meant to produce.
"""

from typing import Any

import pytest

from tests.validator import Case, assert_valid
from tests.validator_support import (
    arbitrated,
    assert_breaks,
    bundle,
    check,
    household,
    idle_version,
    schedule,
    solve,
)

_FIXED: dict[str, Any] = {}
_LIMITED = {"capabilities": {"power_limit": True}}
_ON_OFF = {"capabilities": {"on_off": True}}
_STAGED = {"production_stages": [0.0, 1.0, 3.0]}


def _case(
    forecast: list[float],
    power: list[float],
    mode: dict[str, Any],
    limit: list[float] | None = None,
    on: list[bool] | None = None,
) -> Case:
    """One array with a 4 kW peak that exports what it makes.

    ``limit`` and ``on`` are the commands that go to the inverter.
    """
    result = schedule([-kw for kw in power], {"roof": ("pv", power, None)})
    for t, step in enumerate(result.schedule):
        step.devices["roof"].power_limit_kw = limit[t] if limit else None
        step.devices["roof"].on_off_active = on[t] if on else None
    return Case(
        config=household(pv_arrays={"roof": {"max_power_kw": 4.0} | mode}),
        bundle=bundle(len(power), pv=forecast),
        result=result,
    )


# --- PV-01 ------------------------------------------------------------------


@pytest.mark.parametrize(
    ("forecast", "power"),
    [
        (3.0, 3.1),  # more than the sun gives
        (3.0, 2.9),  # less, while nothing can limit this array
        (5.0, 5.0),  # more than the array can give
        (-0.2, -0.2),  # sensor noise is not consumption
    ],
)
def test_pv_01_a_fixed_array_gives_its_clipped_forecast(forecast: float, power: float) -> None:
    valid = min(4.0, max(0.0, forecast))
    assert check(_case([1.0, forecast], [1.0, valid], _FIXED)) == []
    assert_breaks(_case([1.0, forecast], [1.0, power], _FIXED), "PV-01", step=1, device="roof")


def test_pv_01_a_limited_array_stays_below_its_forecast() -> None:
    power = [0.0, 1.5, 3.0]
    assert check(_case([3.0] * 3, power, _LIMITED, limit=power)) == []
    for wrong in (3.1, -0.1):
        case = _case([3.0], [wrong], _LIMITED, limit=[wrong])
        assert_breaks(case, "PV-01", step=0, device="roof")


@pytest.mark.parametrize("limit", [[3.0, 1.0], None])
def test_pv_01_the_command_does_not_give_the_planned_power(limit: list[float] | None) -> None:
    case = _case([3.0, 3.0], [3.0, 2.0], _LIMITED, limit=limit)
    assert_breaks(case, "PV-01", step=1 if limit else 0, device="roof")


def test_pv_01_each_array_has_its_own_forecast() -> None:
    def pair(east: float, west: float) -> Case:
        return Case(
            config=household(pv_arrays={n: {"max_power_kw": 4.0} for n in ("east", "west")}),
            bundle=bundle(1, pv=5.0, pv_forecasts={"east": [3.0], "west": [2.0]}),
            result=schedule([-(east + west)], {"east": ("pv", [east], None), "west": ("pv", [west], None)}),
        )

    assert check(pair(3.0, 2.0)) == []
    assert_breaks(pair(2.0, 3.0), "PV-01", step=0, device="east")


# --- PV-02 and PV-03 --------------------------------------------------------


@pytest.mark.parametrize(
    ("power", "on"),
    [
        ([0.0, 1.5], [False, True]),  # half of the forecast
        ([0.0, 3.0], [False, False]),  # runs while it is switched off
        ([3.0, 0.0], [True, True]),
    ],
)
def test_pv_02_neither_on_nor_off(power: list[float], on: list[bool]) -> None:
    assert check(_case([3.0, 3.0], [0.0, 3.0], _ON_OFF, on=[False, True])) == []
    assert_breaks(_case([3.0, 3.0], power, _ON_OFF, on=on), "PV-02", step=1, device="roof")


def test_pv_02_there_is_no_command() -> None:
    assert_breaks(_case([3.0], [3.0], _ON_OFF), "PV-02", step=0, device="roof")


@pytest.mark.parametrize(
    ("power", "limit"),
    [
        (1.5, 1.5),  # not a stage
        (2.0, 1.0),  # more than its stage
        (1.0, 3.0),  # less than its stage and the forecast
        (2.0, None),
    ],
)
def test_pv_03_not_the_output_of_a_stage(power: float, limit: float | None) -> None:
    # Stage 3 kW gives 2 kW when there is not more sun.
    assert check(_case([2.0] * 3, [0.0, 1.0, 2.0], _STAGED, limit=[0.0, 1.0, 3.0])) == []
    case = _case([2.0], [power], _STAGED, limit=None if limit is None else [limit])
    assert_breaks(case, "PV-03", step=0, device="roof")


# --- SL-01 ------------------------------------------------------------------


def _loads(house: list[float], shed: list[float]) -> Case:
    """Two loads that should draw 1 kW and 0.5 kW, then 2 kW and 0.5 kW."""
    own = {"house": [1.0, 2.0], "shed": [0.5, 0.5]}
    return Case(
        config=household(static_loads={"house": {}, "shed": {}}),
        bundle=bundle(2, load=[1.5, 2.5], static_load_forecasts=own),
        result=schedule(
            [a + b for a, b in zip(house, shed, strict=True)],
            {
                "house": ("static_load", [-kw for kw in house], None),
                "shed": ("static_load", [-kw for kw in shed], None),
            },
        ),
    )


def test_sl_01_a_load_differs_from_its_own_forecast() -> None:
    assert check(_loads([1.0, 2.0], [0.5, 0.5])) == []
    assert_breaks(_loads([1.0, 1.9], [0.5, 0.5]), "SL-01", step=1, device="house")
    # The sum is right, but the loads are exchanged.
    assert_breaks(_loads([1.0, 0.5], [0.5, 2.0]), "SL-01", step=1, device="house")


def test_sl_01_a_single_load_may_use_the_summed_forecast() -> None:
    def single(kw: float) -> Case:
        return Case(
            config=household(static_loads={"house": {}}),
            bundle=bundle(1, load=1.5),
            result=schedule([kw], {"house": ("static_load", [-kw], None)}),
        )

    assert check(single(1.5)) == []
    assert_breaks(single(3.0), "SL-01", step=0, device="house")


# --- Solved schedules -------------------------------------------------------


@pytest.mark.parametrize(
    "mode", [_FIXED, _LIMITED, _ON_OFF, _STAGED], ids=["fixed", "limited", "on-off", "staged"]
)
def test_solved_pv_schedules_are_valid(mode: dict[str, Any]) -> None:
    """Exporting costs money in half of the steps, so controllable arrays are limited."""
    pv = {"roof": [0.0, 0.5, 2.0, 3.5, 5.0, 3.5, 2.0, 0.5], "shed": [0.0, 0.2, 0.8, 1.0] * 2}
    own = {"house": [0.5] * 8, "pump": [0.0, 1.0] * 4}
    config = household(
        pv_arrays={"roof": {"max_power_kw": 4.0} | mode, "shed": {"max_power_kw": 0.9}},
        static_loads={"house": {}, "pump": {}},
    )
    inputs = bundle(
        8,
        pv=[sum(kw) for kw in zip(*pv.values(), strict=True)],
        pv_forecasts=pv,
        load=[sum(kw) for kw in zip(*own.values(), strict=True)],
        static_load_forecasts=own,
        export_prices=[0.05, -0.1] * 4,
    )
    case = solve(config, inputs)
    produced = [sp.kw for _, sp in case.setpoints("roof")]
    assert max(produced) >= 2.0
    if mode is not _FIXED:
        assert produced[3] < 3.5  # limited, because export costs money there
    assert_valid(arbitrated(case))
    assert_valid(arbitrated(idle_version(case)))
