"""Tests for the arbitration rules of the validator.

Every rule is shown to fail on a schedule that breaks only that rule. The last
tests assign control authority to solved schedules with the real code.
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

_SEGMENTS = [{"power_max_kw": 4.0, "efficiency": 0.95}]
_STORAGE = {"charge_segments": _SEGMENTS, "discharge_segments": _SEGMENTS}
_ALL_FLAGS = {"zero_exchange": True, "v2h": True, "loadbalance": True}


def _house(**sections: Any) -> dict[str, Any]:
    """A battery, a car and solar panels that can each hold the grid at zero."""
    return {
        "batteries": {
            "bat": _STORAGE | {"capacity_kwh": 10.0, "capabilities": {"zero_exchange": True}}
        },
        "ev_chargers": {"car": _STORAGE | {"capacity_kwh": 50.0, "capabilities": _ALL_FLAGS}},
        "pv_arrays": {"roof": {"max_power_kw": 5.0, "capabilities": {"zero_export": True}}},
    } | sections


def _case(
    enforcers: list[set[str]],
    balancing: list[bool] | None = None,
    grid: list[float] | None = None,
    available: bool = True,
    **sections: Any,
) -> Case:
    """A house at rest, in which only the closed-loop flags differ.

    Args:
        enforcers: Per step the devices that hold the grid at zero.
        balancing: Per step whether the car follows the solar surplus.
        grid: Import per step, drawn by a load.
        available: Whether the car is connected.
        sections: Device sections that replace those of ``_house``.
    """
    steps = len(enforcers)
    grid = grid or [0.0] * steps
    result = schedule(
        grid,
        {
            "bat": ("battery", [0.0] * steps, [5.0] * steps),
            "car": ("ev_charger", [0.0] * steps, [20.0] * steps if available else None),
            "roof": ("pv", [0.0] * steps, None),
            "load": ("static_load", [-kw for kw in grid], None),
        },
    )
    for t, step in enumerate(result.schedule):
        for name in ("bat", "car", "roof"):
            step.devices[name].zero_exchange_active = name in enforcers[t]
        step.devices["car"].loadbalance_active = bool(balancing and balancing[t])
    return Case(
        config=household(**_house(static_loads={"load": {}}, **sections)),
        bundle=bundle(
            steps,
            load=grid,
            battery_inputs={"bat": {"soc_kwh": 5.0}},
            ev_inputs={"car": {"soc_kwh": 20.0, "available": available}},
        ),
        result=result,
    )


# --- ARB-01 -----------------------------------------------------------------


def test_arb_01_two_enforcers() -> None:
    assert check(_case([{"bat"}, {"car"}, {"roof"}, set()])) == []
    for pair in ({"bat", "roof"}, {"bat", "car"}, {"car", "roof"}):
        assert_breaks(_case([{"bat"}, pair]), "ARB-01", step=1)


@pytest.mark.parametrize("name", ["bat", "car", "roof"])
def test_arb_01_an_enforcer_without_the_capability(name: str) -> None:
    section = {"bat": "batteries", "car": "ev_chargers", "roof": "pv_arrays"}[name]
    plain = {key: v for key, v in _house()[section][name].items() if key != "capabilities"}
    case = _case([{name}], **{section: {name: plain}})
    assert_breaks(case, "ARB-01", step=0, device=name)


def test_arb_01_a_car_that_is_not_there() -> None:
    assert check(_case([{"bat"}], available=False)) == []
    assert_breaks(_case([{"bat"}, {"car"}], available=False), "ARB-01", step=1, device="car")


@pytest.mark.parametrize("sign", [1.0, -1.0])
def test_arb_01_an_enforcer_undoes_a_planned_exchange(sign: float) -> None:
    """Up to ``exchange_epsilon_kw``, 0.05 by default, counts as no exchange."""
    assert check(_case([{"bat"}, set()], grid=[sign * 0.05, sign])) == []
    assert check(_case([{"bat"}, {"bat"}], grid=[sign * 0.049999, sign * 0.050001])) == []
    assert_breaks(_case([{"bat"}, {"bat"}], grid=[0.0, sign * 0.051]), "ARB-01", step=1, device="bat")
    assert_breaks(_case([{"bat"}, {"bat"}], grid=[0.0, sign]), "ARB-01", step=1, device="bat")


# --- ARB-02 -----------------------------------------------------------------


def test_arb_02_a_car_balances_while_another_device_measures_the_same_current() -> None:
    enforcers: list[set[str]] = [set(), {"roof"}, {"bat"}, {"car"}]
    assert check(_case(enforcers, [True, True, False, False])) == []
    assert_breaks(_case(enforcers, [True, True, True, False]), "ARB-02", step=2, device="car")
    assert_breaks(_case(enforcers, [True, True, False, True]), "ARB-02", step=3, device="car")


# --- Schedules after arbitration --------------------------------------------


@pytest.mark.parametrize("enforcer", ["bat", "car", "roof"])
def test_arbitrated_schedules_are_valid(enforcer: str) -> None:
    """Prices make this house avoid the grid, so it needs an enforcer."""
    # The two other devices lack the capability, or have no energy to give.
    house = _house(static_loads={"load": {}})
    for section, name in (("batteries", "bat"), ("ev_chargers", "car"), ("pv_arrays", "roof")):
        if name != enforcer:
            capabilities = {"loadbalance": True} if name == "car" else {}
            house[section] = {name: house[section][name] | {"capabilities": capabilities}}
    inputs = bundle(
        8,
        load=1.0,
        pv=[0.0, 2.0, 1.0, 3.0] * 2,
        prices=0.40,
        export_prices=0.01,
        battery_inputs={"bat": {"soc_kwh": 5.0}},
        ev_inputs={"car": {"soc_kwh": 20.0, "available": True}},
    )
    case = arbitrated(solve(household(**house), inputs))
    flags = [step.devices[enforcer].zero_exchange_active for step in case.result.schedule]
    assert any(flags)
    assert_valid(case)
    assert_valid(arbitrated(idle_version(case)))
