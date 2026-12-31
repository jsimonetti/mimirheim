"""Tests for a tank that starts in its range, or too hot, and cannot be kept warm.

Such a tank must not cost the house its schedule. The water then stays as close
to ``min_temp_c`` as possible, and is never heated above ``setpoint_c``. A tank
that can be kept warm is still kept warm, whatever that costs. The same tests for
rooms, heat demands and cars are in ``test_limits_that_cannot_be_kept.py``.

Every case goes through ``build_and_solve``. What is possible is worked out by
hand in the comments, or found by trying every schedule there is, without a
solver.

The numbers can be followed by hand. The large tank holds 1 kWh per degree. A step
of heat is 1 kWh, so it adds 1 C. At 2 K per hour the tank loses 0.5 C in a step.
The small tank of 100 litres gains 8.6 C in a step.
"""

from __future__ import annotations

import itertools
import logging
from collections.abc import Sequence
from datetime import timedelta
from typing import Any

import pytest

from tests.validator import Case, assert_valid
from tests.validator_support import T0, arbitrated, bundle, household, solve

_LITRES_OF_1_KWH_PER_K = 3600 / 4.186

# Both give the tank 1 kWh of heat in a step: the boiler at 4 kW, the combi at 2 kW.
_BOILER = {"elec_power_kw": 4.0, "cop": 1.0}
_COMBI = {"elec_power_kw": 2.0, "cop_dhw": 2.0, "cop_sh": 4.0}
_TANK = {
    "volume_liters": _LITRES_OF_1_KWH_PER_K,
    "setpoint_c": 60.0,
    "min_temp_c": 50.0,
    "cooling_rate_k_per_hour": 2.0,
    "min_run_steps": 0,
}
_SMALL_TANK = _TANK | {"volume_liters": 100.0, "setpoint_c": 50.5}

_STRATEGIES = ["minimize_cost", "minimize_consumption", "balanced"]
# So high that a penalty with a fixed weight would lose from it.
_EXTREME = 1e5

each_heater = pytest.mark.parametrize("heater", [_BOILER, _COMBI], ids=["boiler", "combi"])


def _house(
    heater: dict[str, Any],
    prices: Sequence[float],
    *,
    start: float,
    needed: float = 0.0,
    import_kw: float = 10.0,
    strategy: str = "minimize_cost",
    car: dict[str, Any] | None = None,
    tank: dict[str, Any] | None = None,
    room: dict[str, Any] | None = None,
    **inputs: Any,
) -> Case:
    """Solve a house with a tank ``tank`` and, with ``car``, a car that leaves at the end."""
    kind, field = "thermal_boilers", "thermal_boiler_inputs"
    state: dict[str, Any] = {"current_temp_c": start}
    if "cop_dhw" in heater:
        kind, field = "combi_heat_pumps", "combi_hp_inputs"
        state |= {"heat_needed_kwh": needed} | (room or {})
    sections: dict[str, Any] = {
        "solver": {"threads": 1},
        "static_loads": {"load": {}},
        "grid": {"import_limit_kw": import_kw, "export_limit_kw": 10.0},
        kind: {"tank": _TANK | heater | (tank or {})},
    }
    inputs[field] = {"tank": state}
    if car is not None:
        charger = {"capacity_kwh": 40.0, "charge_segments": [{"power_max_kw": 4.0, "efficiency": 1.0}]}
        sections["ev_chargers"] = {"car": charger}
        leaves = {"window_latest": T0 + timedelta(minutes=15 * len(prices)), "available": True}
        inputs["ev_inputs"] = {"car": leaves | car}
    return solve(
        household(**sections),
        bundle(
            len(prices),
            prices=list(prices),
            export_prices=[price - 0.02 for price in prices],
            strategy=strategy,
            **inputs,
        ),
    )


def _on(case: Case) -> list[int]:
    """Return 1 for each step in which the tank is heated."""
    if case.config.combi_heat_pumps:
        return [int(kw > 0.1) for kw in case.internal("tank", "hot_water_kw")]
    return [int(setpoint.kw < -0.1) for _, setpoint in case.setpoints("tank")]


def _charged(case: Case) -> float:
    """Return what the car gets, in kWh."""
    return sum(-setpoint.kw for _, setpoint in case.setpoints("car")) / 4.0


def _temperatures(on: Sequence[int], start: float, cooling: float, rise: float) -> list[float]:
    """Return the temperature after each step."""
    temperatures = []
    for step in on:
        start += rise * step - cooling
        temperatures.append(start)
    return temperatures


def _warnings(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING]


# --- Each reproduction gives a schedule, and a warning ------------------------


@each_heater
@pytest.mark.parametrize(
    ("start", "tank", "import_kw", "expected", "missed"),
    [
        # 50.5 C falls by 1 C in each step, also with heat, to 42.5 C.
        pytest.param(50.5, {"cooling_rate_k_per_hour": 8.0}, 10.0, [1] * 8, "7.50 C", id="cools-too-fast"),
        # 50.6 C falls to 46.6 C.
        pytest.param(50.6, {}, 1.5, [0] * 8, "3.40 C", id="small-connection"),
        # 50.2 C falls to 46.2 C. A step of heat would take it far above 50.5 C.
        pytest.param(50.2, _SMALL_TANK, 10.0, [0] * 8, "3.80 C", id="heat-does-not-fit"),
        # 51.4 C falls to 47.4 C.
        pytest.param(51.4, {"setpoint_c": 51.0}, 1.5, [0] * 8, "2.60 C", id="starts-too-hot"),
    ],
)
def test_a_tank_that_cannot_stay_warm_gives_a_schedule(
    heater: dict[str, Any],
    start: float,
    tank: dict[str, Any],
    import_kw: float,
    expected: list[int],
    missed: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    case = _house(heater, [0.30] * 8, start=start, tank=tank, import_kw=import_kw)
    assert _on(case) == expected
    assert_valid(arbitrated(case))
    [warning] = _warnings(caplog)
    assert warning.startswith("tank: a tank temperature of at least 50 C cannot be kept")
    assert missed in warning


# --- The smallest shortfall, compared with every schedule there is ------------


def _may_run(
    on: Sequence[int], start: float, cooling: float, rise: float, setpoint: float, minimum: int
) -> bool:
    """Return whether no heat passes the setpoint, and each run ends late enough.

    A run may end before its minimum when one more step of heat does not fit.
    """
    before, length = start, 0
    for step in on:
        fits = before - cooling + rise <= setpoint + 1e-9
        if step and not fits:
            return False
        if not step and 0 < length < minimum and fits:
            return False
        length = length + 1 if step else 0
        before += rise * step - cooling
    return True


@each_heater
@pytest.mark.parametrize("minimum", [0, 3])
@pytest.mark.parametrize(
    ("start", "tank", "blocked"),
    [
        pytest.param(50.6, {"cooling_rate_k_per_hour": 3.0}, (2, 3, 4, 6), id="full-connection"),
        pytest.param(51.0, {"cooling_rate_k_per_hour": 7.0, "setpoint_c": 51.5}, (), id="cools-too-fast"),
        pytest.param(50.2, _SMALL_TANK | {"cooling_rate_k_per_hour": 9.0}, (6,), id="heat-does-not-fit"),
        pytest.param(52.0, {"setpoint_c": 51.0}, (3, 4, 5, 6, 7), id="starts-too-hot"),
    ],
)
def test_no_schedule_keeps_the_tank_warmer(
    heater: dict[str, Any], start: float, tank: dict[str, Any], blocked: tuple[int, ...], minimum: int
) -> None:
    settings = _TANK | tank
    cooling = settings["cooling_rate_k_per_hour"] / 4.0
    rise = _LITRES_OF_1_KWH_PER_K / settings["volume_liters"]

    def too_cold(on: Sequence[int]) -> float:
        return sum(max(0.0, 50.0 - temp) for temp in _temperatures(on, start, cooling, rise))

    least = min(
        too_cold(on)
        for on in itertools.product((0, 1), repeat=8)
        if _may_run(on, start, cooling, rise, settings["setpoint_c"], minimum)
        and not any(on[t] for t in blocked)
    )
    assert least > 0.01, "the tank can stay warm, so this shows nothing"

    case = _house(
        heater,
        [0.50, -0.20, 0.90, 0.05, 3.00, 0.10, -0.40, 0.20],
        start=start,
        tank=tank | {"min_run_steps": minimum},
        import_kw=5.0,
        load=[4.0 if t in blocked else 0.5 for t in range(8)],
    )
    assert _may_run(_on(case), start, cooling, rise, settings["setpoint_c"], minimum)
    assert too_cold(_on(case)) == pytest.approx(least, abs=1e-3)
    assert_valid(arbitrated(case))


@pytest.mark.parametrize("strategy", _STRATEGIES)
@pytest.mark.parametrize("price", [_EXTREME, -_EXTREME])
def test_no_price_changes_how_warm_a_lost_tank_stays(price: float, strategy: str) -> None:
    tank = {"cooling_rate_k_per_hour": 8.0}
    case = _house(_BOILER, [price] * 6, start=50.5, tank=tank, strategy=strategy)
    assert _on(case) == [1] * 6


@each_heater
def test_a_tank_that_is_lost_later_is_not_heated_above_its_setpoint_first(
    heater: dict[str, Any],
) -> None:
    """The connection is full from step 4, and heat before that would help."""
    case = _house(
        heater, [-1.0] * 12, start=50.4, tank={"setpoint_c": 51.0}, import_kw=5.0, load=[0.0] * 4 + [4.0] * 8
    )
    temperatures = _temperatures(_on(case), 50.4, 0.5, 1.0)
    # 50.4 C, less 0.5 C in each step, plus whole degrees: 50.4 C is the most after step 3.
    assert temperatures[3] == pytest.approx(50.4)
    assert max(temperatures) <= 51.0 + 1e-6


# --- A tank that can stay warm does so, whatever it costs ---------------------


@each_heater
@pytest.mark.parametrize("strategy", _STRATEGIES)
@pytest.mark.parametrize("price", [_EXTREME, -_EXTREME])
def test_no_price_buys_off_a_tank_that_can_stay_warm(
    heater: dict[str, Any], price: float, strategy: str, caplog: pytest.LogCaptureFixture
) -> None:
    """The tank needs heat at the high price, and must not get too much at the low one."""
    case = _house(heater, [price] * 12, start=50.6, tank={"setpoint_c": 52.0}, strategy=strategy)
    temperatures = _temperatures(_on(case), 50.6, 0.5, 1.0)
    assert all(50.0 - 1e-6 <= temp <= 52.0 + 1e-6 for temp in temperatures)
    assert_valid(arbitrated(case))
    assert not _warnings(caplog)


@each_heater
@pytest.mark.parametrize("price", [_EXTREME, -_EXTREME])
def test_a_tank_stays_warm_beside_a_car_that_cannot_be_charged(
    heater: dict[str, Any], price: float, caplog: pytest.LogCaptureFixture
) -> None:
    # The car needs all eight steps, and the load takes the whole connection in two.
    case = _house(
        heater,
        [price] * 8,
        start=50.6,
        tank={"setpoint_c": 52.0},
        car={"soc_kwh": 10.0, "target_soc_kwh": 18.0},
        load=[0.0, 0.0, 10.0, 0.0, 0.0, 10.0, 0.0, 0.0],
    )
    temperatures = _temperatures(_on(case), 50.6, 0.5, 1.0)
    assert all(50.0 - 1e-6 <= temp <= 52.0 + 1e-6 for temp in temperatures)
    [warning] = _warnings(caplog)
    assert warning.startswith("car: ")


@each_heater
@pytest.mark.parametrize("price", [_EXTREME, -_EXTREME])
def test_a_car_gets_its_charge_beside_a_tank_that_is_lost(
    heater: dict[str, Any], price: float, caplog: pytest.LogCaptureFixture
) -> None:
    tank = {"cooling_rate_k_per_hour": 8.0}
    car = {"soc_kwh": 10.0, "target_soc_kwh": 16.0}
    case = _house(heater, [price] * 8, start=50.5, tank=tank, car=car)
    assert _on(case) == [1] * 8
    assert _charged(case) >= 6.0 - 1e-3
    [warning] = _warnings(caplog)
    assert warning.startswith("tank: ")


# --- Several devices that do not fit together ---------------------------------


def test_the_smallest_total_shortfall_decides_between_a_tank_and_a_car(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The connection carries the boiler or the car, and the car needs all four steps.

    Unheated, the tank ends the steps at 50.0, 49.5, 49.0 and 48.5 C. One degree is
    1 kWh, as is one step of the car. The total shortfall is:

    - without heat: 0.5 + 1.0 + 1.5 = 3.0 kWh for the tank;
    - with one step of heat, in time for step 1: 0.5 kWh for the tank and 1 for the car;
    - with two steps of heat: 2 kWh for the car.
    """
    car = {"soc_kwh": 10.0, "target_soc_kwh": 14.0}
    case = _house(_BOILER, [0.30] * 4, start=50.5, car=car, import_kw=4.0)
    assert sum(_on(case)[:2]) == sum(_on(case)) == 1
    assert _charged(case) == pytest.approx(3.0, abs=1e-3)
    assert_valid(arbitrated(case))
    for_car, for_tank = sorted(_warnings(caplog))
    assert "car" in for_car and "1.00 kWh" in for_car
    assert "tank" in for_tank and "0.50 C" in for_tank


def test_a_tank_counts_in_electricity_and_not_in_heat() -> None:
    """The same tank with a heat pump of 1 kW: a degree is now 0.25 kWh of electricity.

    A step of heat takes 0.25 kWh from the car. The total shortfall is 0.75 kWh without
    heat, 0.125 + 0.25 with one step, and 0.5 for the car with two. In heat, half a
    degree would count for 0.5 kWh, and two steps would be better than one.
    """
    car = {"soc_kwh": 10.0, "target_soc_kwh": 14.0}
    heat_pump = {"elec_power_kw": 1.0, "cop": 4.0}
    case = _house(heat_pump, [0.30] * 4, start=50.5, car=car, import_kw=4.0)
    assert sum(_on(case)[:2]) == sum(_on(case)) == 1
    assert _charged(case) == pytest.approx(3.75, abs=1e-3)


def test_a_combi_heats_the_house_while_the_heat_does_not_fit_in_its_tank() -> None:
    """The tank is lost in every step, but that is no reason to leave the house cold.

    The unit gives the house 2 kWh in a step, so the demand takes all eight steps.
    """
    case = _house(_COMBI, [0.30] * 8, start=50.2, tank=_SMALL_TANK, needed=16.0)
    assert _on(case) == [0] * 8
    assert min(case.internal("tank", "space_heating_kw")) == pytest.approx(2.0)
    assert_valid(arbitrated(case))


@pytest.mark.rule("BTM-09")
def test_a_cold_house_takes_no_heat_from_the_tank_of_a_combi() -> None:
    """In this frost the room is lost, but the tank can stay warm, so it does.

    One degree of the room counts for as much as one of the tank, and the room is
    much further from its band. The smallest total alone would let the water cool.
    """
    building = {
        "thermal_capacity_kwh_per_k": 2.0,
        "heat_loss_coeff_kw_per_k": 0.8,
        "comfort_min_c": 19.0,
        "comfort_max_c": 21.0,
    }
    case = _house(
        _COMBI,
        [0.30] * 8,
        start=50.6,
        tank={"building_thermal": building},
        room={"current_indoor_temp_c": 20.0, "outdoor_temp_forecast_c": [-20.0] * 8},
    )
    temperatures = _temperatures(_on(case), 50.6, 0.5, 1.0)
    assert min(temperatures) >= 50.0 - 1e-6
    # The water needs 4 of the 8 steps at most, and the room gets all others.
    room = [int(kw > 0.1) for kw in case.internal("tank", "space_heating_kw")]
    assert [a + b for a, b in zip(_on(case), room, strict=True)] == [1] * 8
    assert sum(_on(case)) == 4
    assert_valid(arbitrated(case))


@pytest.mark.parametrize("blocked", [(0, 3), (1, 4)])
def test_no_plan_of_a_combi_has_a_smaller_total_shortfall(blocked: tuple[int, ...]) -> None:
    """Try every division of six steps between water, the house and nothing.

    The tank counts in the electricity that makes up for it: 0.5 kWh per degree.
    The house gets no heat in a step that leaves the tank too cold.
    """
    cooling, start, needed = 0.75, 50.6, 4.0

    def missed(plan: Sequence[str]) -> float:
        water = [int(use == "water") for use in plan]
        cold = sum(max(0.0, 50.0 - temp) for temp in _temperatures(water, start, cooling, 1.0))
        return 0.5 * cold + max(0.0, needed - 2.0 * plan.count("house"))

    def water_goes_first(plan: Sequence[str]) -> bool:
        water = [int(use == "water") for use in plan]
        temperatures = _temperatures(water, start, cooling, 1.0)
        return all(use != "house" or temp >= 50.0 for use, temp in zip(plan, temperatures, strict=True))

    least = min(
        missed(plan)
        for plan in itertools.product(("water", "house", "off"), repeat=6)
        if all(plan[t] == "off" for t in blocked) and water_goes_first(plan)
    )
    assert least > 0.01
    case = _house(
        _COMBI,
        [0.30] * 6,
        start=start,
        needed=needed,
        tank={"cooling_rate_k_per_hour": 4 * cooling},
        import_kw=3.0,
        load=[2.0 if t in blocked else 0.5 for t in range(6)],
    )
    house = case.internal("tank", "space_heating_kw")
    plan = [
        "water" if water else "house" if kw > 0.1 else "off"
        for water, kw in zip(_on(case), house, strict=True)
    ]
    assert missed(plan) == pytest.approx(least, abs=1e-3)
    assert_valid(arbitrated(case))
