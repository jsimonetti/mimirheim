"""Tests for a household that starts with a measured state outside its range.

Every case goes through ``build_and_solve``. The expected number of steps is
worked out by hand in the comments, because the validator only says whether a
schedule is allowed.

The numbers are round on purpose:

- The tank holds 1 kWh per degree, gains 1 C in a step at 4 kW, and always
  loses 0.5 C per step.
- The house holds 2 kWh per degree and loses a tenth of the difference with
  outside, 10 C, in a step. A step at 16 kW of heat adds 2 C.
- Batteries have no losses unless a test says so.
"""

from __future__ import annotations

import itertools
import logging
import time
from datetime import timedelta
from typing import Any

import pytest

from mimirheim.core.solver_backend import HighsSolverBackend
from tests.validator import Case, assert_valid
from tests.validator_support import T0, arbitrated, bundle, household, idle_version, solve

_TANK = {
    "volume_liters": 3600 / 4.186,
    "elec_power_kw": 4.0,
    "setpoint_c": 60.0,
    "min_temp_c": 50.0,
    "cooling_rate_k_per_hour": 2.0,
}
_HOUSE = {
    "thermal_capacity_kwh_per_k": 2.0,
    "heat_loss_coeff_kw_per_k": 0.8,
    "comfort_min_c": 19.0,
    "comfort_max_c": 21.0,
}
_FOUR_KW = [{"power_max_kw": 4.0, "efficiency": 1.0}]
_BATTERY = {
    "capacity_kwh": 10.0,
    "min_soc_kwh": 3.0,
    "charge_segments": _FOUR_KW,
    "discharge_segments": _FOUR_KW,
}
_SECTIONS = {
    "boiler": ("thermal_boilers", "thermal_boiler_inputs"),
    "space": ("space_heating_hps", "space_heating_inputs"),
    "combi": ("combi_heat_pumps", "combi_hp_inputs"),
    "battery": ("batteries", "battery_inputs"),
    "car": ("ev_chargers", "ev_inputs"),
    "hybrid": ("hybrid_inverters", "hybrid_inverter_inputs"),
}
_HYBRID = {
    "capacity_kwh": 10.0,
    "min_soc_kwh": 3.0,
    "max_charge_kw": 4.0,
    "max_discharge_kw": 4.0,
    "battery_charge_efficiency": 1.0,
    "battery_discharge_efficiency": 1.0,
    "inverter_efficiency": 1.0,
    "max_pv_kw": 5.0,
}

# Heating or charging is expensive at first, so only the rules make it happen then.
_LATE_IS_CHEAP = [0.60] * 8 + [0.05] * 8


def _solve(
    kind: str,
    config: dict[str, Any],
    state: dict[str, Any],
    prices: list[float] | None = None,
    sections: dict[str, Any] | None = None,
    **inputs: Any,
) -> Case:
    """Solve a house whose only flexible device is ``dev``."""
    section, field = _SECTIONS[kind]
    prices = prices or _LATE_IS_CHEAP
    if "building_thermal" in config:
        state = {"outdoor_temp_forecast_c": [10.0] * len(prices)} | state
    if kind == "hybrid":
        state = {"pv_forecast_kw": [0.0] * len(prices)} | state
    house = {"static_loads": {"load": {}}, "solver": {"threads": 1}} | (sections or {})
    inputs = {"export_prices": [p - 0.02 for p in prices], "load": 0.5} | inputs
    return solve(
        household(**{section: {"dev": config}}, **house),
        bundle(len(prices), prices=prices, **{field: {"dev": state}}, **inputs),
    )


def _power(case: Case) -> list[float]:
    """Return the power of the device per step, rounded. Positive is production."""
    return [round(setpoint.kw, 3) + 0.0 for _, setpoint in case.setpoints("dev")]


def _soc(case: Case) -> list[float]:
    return [round(setpoint.soc_kwh or 0.0, 3) for _, setpoint in case.setpoints("dev")]


# --- Tanks --------------------------------------------------------------------


@pytest.mark.parametrize("start", [61.0, 75.0])
def test_a_tank_above_its_setpoint_waits_until_it_has_cooled(start: float) -> None:
    # Heating pays, and pays most at first, so only the setpoint keeps the boiler
    # off. The tank loses 0.5 C per step: a step of heat fits again at 59.5 C.
    prices = [round(-1.0 + 0.0125 * t, 4) for t in range(80)]
    case = _solve("boiler", _TANK, {"current_temp_c": start}, prices=prices)
    waits = round((start - 59.5) / 0.5)
    assert _power(case)[: waits + 1] == [0.0] * waits + [-4.0]
    assert_valid(case)


def test_a_tank_below_its_minimum_is_heated_at_once() -> None:
    # 48.2 C gains 0.5 C net per step, so it takes four steps to pass 50 C.
    case = _solve("boiler", _TANK, {"current_temp_c": 48.2})
    assert _power(case)[:4] == [-4.0] * 4
    assert_valid(case)


def test_a_tank_that_cools_faster_than_it_is_heated_gets_all_the_heat() -> None:
    config = _TANK | {"cooling_rate_k_per_hour": 8.0}
    case = _solve("boiler", config, {"current_temp_c": 45.0})
    assert _power(case) == [-4.0] * 16
    assert_valid(case)


def test_a_minimum_run_starts_after_a_hot_tank_has_cooled() -> None:
    config = _TANK | {"min_run_steps": 4}
    case = _solve("boiler", config, {"current_temp_c": 61.0}, prices=[-1.0] * 12 + [0.0] * 12)
    assert -4.0 in _power(case)
    assert_valid(case)


# --- Rooms --------------------------------------------------------------------

_SPACE = {"elec_power_kw": 4.0, "cop": 4.0, "min_run_steps": 0, "building_thermal": _HOUSE}
_STAGED = {
    "stages": [{"elec_kw": 0.0, "cop": 0.0}, {"elec_kw": 2.0, "cop": 4.0}, {"elec_kw": 4.0, "cop": 4.0}],
    "min_run_steps": 0,
    "building_thermal": _HOUSE,
}


@pytest.mark.rule("BTM-02")
@pytest.mark.parametrize("config", [_SPACE, _STAGED], ids=["on-off", "staged"])
def test_a_cold_room_is_heated_at_full_power(config: dict[str, Any]) -> None:
    # 15 C: 16.5, 17.85 and 19.065 C with a step of full heat each.
    case = _solve("space", config, {"heat_needed_kwh": 0.0, "current_indoor_temp_c": 15.0})
    assert _power(case)[:2] == [-4.0, -4.0]
    assert_valid(case)


@pytest.mark.rule("BTM-02")
@pytest.mark.parametrize("config", [_SPACE, _STAGED], ids=["on-off", "staged"])
def test_a_warm_room_is_not_heated(config: dict[str, Any]) -> None:
    # 25 C: 23.5, 22.15, and then 20.935 C, where the band starts.
    state = {"heat_needed_kwh": 0.0, "current_indoor_temp_c": 25.0}
    case = _solve("space", config, state, prices=[-1.0] * 12)
    assert _power(case)[:3] == [0.0, 0.0, 0.0]
    assert_valid(case)


@pytest.mark.rule("BTM-05")
def test_a_room_that_the_weather_keeps_too_warm_still_gives_a_schedule() -> None:
    state = {
        "heat_needed_kwh": 0.0,
        "current_indoor_temp_c": 22.0,
        "outdoor_temp_forecast_c": [30.0] * 16,
    }
    case = _solve("space", _SPACE, state, prices=[-1.0] * 16)
    assert _power(case) == [0.0] * 16
    assert_valid(case)


@pytest.mark.rule("BTM-05")
def test_a_room_that_cannot_be_kept_warm_gets_all_the_heat() -> None:
    # At -90 C outside, a step at full power adds less than the house loses.
    state = {
        "heat_needed_kwh": 0.0,
        "current_indoor_temp_c": 18.0,
        "outdoor_temp_forecast_c": [-90.0] * 16,
    }
    case = _solve("space", _SPACE, state)
    assert _power(case) == [-4.0] * 16
    assert_valid(case)


# --- Combined heat pump -------------------------------------------------------

# A step heats the tank by 1 C, or gives 3 kWh of space heating.
_COMBI = _TANK | {"cop_dhw": 1.0, "cop_sh": 3.0, "min_run_steps": 0}


@pytest.mark.parametrize("start", [48.2, 63.0])
@pytest.mark.parametrize("needed", [0.0, 6.0])
def test_the_tank_of_a_combi_recovers(start: float, needed: float) -> None:
    case = _solve("combi", _COMBI, {"current_temp_c": start, "heat_needed_kwh": needed})
    water = [round(kw) for kw in case.internal("dev", "hot_water_kw")]
    assert water[:4] == ([4, 4, 4, 4] if start < 50.0 else [0, 0, 0, 0])
    assert_valid(case)


@pytest.mark.parametrize("start", [47.0, 70.0])
def test_a_minimum_run_may_end_when_the_tank_is_full_during_recovery(start: float) -> None:
    # A step of heat is 8 C and the range is 10 C, so a run of 4 steps never fits.
    config = _TANK | {"cop": 8.0, "min_run_steps": 4}
    case = _solve("boiler", config, {"current_temp_c": start}, prices=[0.3] * 40)
    assert _power(case)[0] == (-4.0 if start < 50.0 else 0.0)
    assert_valid(case)


def test_a_combi_with_a_hot_tank_stops_when_the_house_has_its_heat() -> None:
    # One step of 3 kWh is all the house needs, and the tank has no room for heat.
    config = _COMBI | {"min_run_steps": 4}
    case = _solve("combi", config, {"current_temp_c": 75.0, "heat_needed_kwh": 3.0})
    assert sum(_power(case)) == -4.0
    assert_valid(case)


@pytest.mark.parametrize("indoor", [15.0, 23.0])
@pytest.mark.parametrize("tank", [48.2, 63.0])
def test_a_combi_with_a_minimum_run_recovers_tank_and_room(tank: float, indoor: float) -> None:
    config = _COMBI | {"cop_sh": 4.0, "building_thermal": _HOUSE, "min_run_steps": 3}
    state = {"current_temp_c": tank, "heat_needed_kwh": 0.0, "current_indoor_temp_c": indoor}
    assert_valid(_solve("combi", config, state | {"outdoor_temp_forecast_c": [15.0] * 16}))


def test_a_cold_tank_with_a_minimum_run_waits_for_the_connection() -> None:
    # The load leaves no room for the boiler in steps 1 and 2, so a run of two
    # steps cannot start in step 0. The validator does not know that excuse.
    case = _solve(
        "boiler",
        _TANK | {"min_run_steps": 2},
        {"current_temp_c": 48.2},
        load=[0.5, 7.0, 7.0] + [0.5] * 13,
    )
    assert _power(case)[:4] == [0.0, 0.0, 0.0, -4.0]


@pytest.mark.rule("BTM-09")
def test_a_combi_with_a_cold_tank_and_a_cold_room_recovers_both() -> None:
    config = _COMBI | {"cop_sh": 4.0, "building_thermal": _HOUSE}
    state = {"current_temp_c": 49.4, "heat_needed_kwh": 0.0, "current_indoor_temp_c": 18.0}
    warm = {"outdoor_temp_forecast_c": [15.0] * 16}
    case = _solve("combi", config, state | warm)
    assert _power(case)[:3] == [-4.0] * 3
    assert_valid(case)


# --- Heat demand out of reach -------------------------------------------------


@pytest.mark.rule("SH-05")
@pytest.mark.rule("SH-06")
@pytest.mark.parametrize(
    "config",
    [
        {"elec_power_kw": 2.0, "cop": 4.0, "min_run_steps": 3},
        {"stages": [{"elec_kw": 0.0, "cop": 0.0}, {"elec_kw": 1.0, "cop": 5.0}, {"elec_kw": 2.0, "cop": 4.0}]},
    ],
    ids=["on-off", "staged"],
)
def test_a_demand_out_of_reach_gives_all_the_heat_there_is(
    config: dict[str, Any], caplog: pytest.LogCaptureFixture
) -> None:
    # 8 kW of heat for 4 hours is 32 kWh.
    with caplog.at_level(logging.WARNING, logger="mimirheim.solver"):
        case = _solve("space", config, {"heat_needed_kwh": 50.0})
    assert _power(case) == [-2.0] * 16
    assert_valid(case)
    [warning] = [r.getMessage() for r in caplog.records]
    assert "dev" in warning and "50.0" in warning and "32.0" in warning


@pytest.mark.rule("SH-06")
def test_a_demand_that_is_just_in_reach_is_met_without_a_warning(
    caplog: pytest.LogCaptureFixture,
) -> None:
    config = {"elec_power_kw": 2.0, "cop": 4.0, "min_run_steps": 0}
    with caplog.at_level(logging.WARNING, logger="mimirheim.solver"):
        case = _solve("space", config, {"heat_needed_kwh": 32.0})
    assert _power(case) == [-2.0] * 16
    assert not caplog.records


@pytest.mark.rule("CHP-01")
@pytest.mark.rule("CHP-05")
def test_a_combi_gives_the_heat_that_hot_water_leaves_room_for(
    caplog: pytest.LogCaptureFixture,
) -> None:
    # The tank loses 8 C in 16 steps, from 52 to 44 C. Six steps of heat keep it
    # at 50 C, and leave ten for the house: 30 kWh.
    with caplog.at_level(logging.WARNING, logger="mimirheim.solver"):
        case = _solve("combi", _COMBI, {"current_temp_c": 52.0, "heat_needed_kwh": 40.0})
    assert sum(case.internal("dev", "space_heating_kw")) == pytest.approx(40.0)
    assert sum(case.internal("dev", "hot_water_kw")) == pytest.approx(24.0)
    assert_valid(case)
    [warning] = [r.getMessage() for r in caplog.records]
    assert "dev" in warning and "40.0" in warning and "30.0" in warning


@pytest.mark.rule("CHP-05")
def test_a_combi_meets_a_demand_that_just_fits_beside_hot_water(
    caplog: pytest.LogCaptureFixture,
) -> None:
    with caplog.at_level(logging.WARNING, logger="mimirheim.solver"):
        case = _solve("combi", _COMBI, {"current_temp_c": 52.0, "heat_needed_kwh": 30.0})
    assert sum(case.internal("dev", "space_heating_kw")) == pytest.approx(40.0)
    assert_valid(case)
    assert not caplog.records


def _most_steps_for_the_house(start: float, cooling: float, steps: int) -> int:
    """Return the most steps without water of any plan that keeps the tank from 50 to 60 C."""

    def stays_in_range(water: tuple[int, ...]) -> bool:
        ends = itertools.accumulate(water, lambda temp, on: temp - cooling + on, initial=start)
        return all(50.0 - 1e-6 <= temp <= 60.0 + 1e-6 for temp in list(ends)[1:])

    plans = itertools.product((0, 1), repeat=steps)
    return max(steps - sum(water) for water in plans if stays_in_range(water))


@pytest.mark.rule("CHP-05")
@pytest.mark.parametrize(
    ("start", "cooling", "house_steps"),
    [
        (54.0, 1.5, 0),  # heat in every step ends at 50 C, as in households 3845 and 5405
        (54.9, 1.5, 0),  # ends at 50.9 C: a step less is 0.1 C too cold
        (57.0, 1.5, 3),
        (59.6, 2.0, 1),
        (52.0, 1.0, 2),  # heat keeps the tank just where it is
        (52.0, 0.5, 6),
    ],
)
def test_a_combi_counts_on_the_steps_that_a_fast_cooling_tank_needs_later(
    start: float, cooling: float, house_steps: int, caplog: pytest.LogCaptureFixture
) -> None:
    """A tank that cools faster than it is heated needs its heat before it is too cold."""
    assert _most_steps_for_the_house(start, cooling, 8) == house_steps
    config = _COMBI | {"cooling_rate_k_per_hour": 4 * cooling}
    with caplog.at_level(logging.INFO, logger="mimirheim.solver"):
        case = _solve("combi", config, {"current_temp_c": start, "heat_needed_kwh": 40.0}, [0.3] * 8)
    assert sum(case.internal("dev", "space_heating_kw")) == pytest.approx(4.0 * house_steps)
    assert_valid(case)
    # One step gives the house 3 kWh. Nothing else in the house is in the way, so
    # there is no second message that says so.
    [message] = [r.getMessage() for r in caplog.records if r.getMessage().startswith("dev")]
    assert f"at most {3.0 * house_steps:.1f} kWh" in message


@pytest.mark.rule("BTM-09")
def test_a_cold_room_waits_for_the_steps_that_a_fast_cooling_tank_needs_later() -> None:
    """The room starts below its band. The tank can spare three of eight steps."""
    config = _COMBI | {"cooling_rate_k_per_hour": 6.0, "building_thermal": _HOUSE}
    state = {"current_temp_c": 57.0, "heat_needed_kwh": 0.0, "current_indoor_temp_c": 15.0}
    case = _solve("combi", config, state, [0.3] * 8)
    assert sum(case.internal("dev", "hot_water_kw")) == pytest.approx(4.0 * 5)
    assert sum(case.internal("dev", "space_heating_kw")) == pytest.approx(4.0 * 3)
    assert_valid(case)


@pytest.mark.rule("SH-05")
def test_a_demand_out_of_reach_leaves_room_for_the_rest_of_the_house() -> None:
    """The connection carries the load and the heat pump in only half of the steps."""
    config = {"elec_power_kw": 2.0, "cop": 4.0, "min_run_steps": 0}
    case = _solve(
        "space",
        config,
        {"heat_needed_kwh": 50.0},
        load=[1.0, 2.0] * 8,
        sections={"grid": {"import_limit_kw": 3.0, "export_limit_kw": 3.0}},
    )
    assert _power(case) == [-2.0, 0.0] * 8


_IN_THE_WAY = {
    # Hot water takes every step, and still the tank does not stay at 50 C.
    "hot-water": ("combi", _COMBI | {"cooling_rate_k_per_hour": 6.0}, {"current_temp_c": 52.0}, {}),
    # The load leaves room for the heat pump in only half of the steps.
    "connection": (
        "space",
        {"elec_power_kw": 2.0, "cop": 4.0, "min_run_steps": 0},
        {},
        {
            "load": [1.0, 2.0] * 4,
            "sections": {"grid": {"import_limit_kw": 3.0, "export_limit_kw": 3.0}},
        },
    ),
}


@pytest.mark.parametrize(("kind", "config", "state", "house"), _IN_THE_WAY.values(), ids=_IN_THE_WAY)
def test_the_log_does_not_pick_a_cause_for_heat_that_is_missing(
    kind: str,
    config: dict[str, Any],
    state: dict[str, Any],
    house: dict[str, Any],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The solver only says how much is missing, so the message names what can be the cause."""
    with caplog.at_level(logging.INFO, logger="mimirheim.solver"):
        _solve(kind, config, state | {"heat_needed_kwh": 40.0}, [0.3] * 8, **house)
    [message] = [r.getMessage() for r in caplog.records if "more slowly" in r.getMessage()]
    assert message.startswith("dev ")
    assert "because" not in message
    assert "can be the rest of the house" in message and "hot water" in message


def test_the_heat_within_reach_is_for_a_schedule_that_keeps_every_limit(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A plan that cannot keep the tank warm can give the house more heat than the warning says.

    A step of heat adds 5 C to the tank, which has a range of only 2 C. So the plan
    waits until the water is at 47 C or below, and the house gets those steps.
    """
    config = _COMBI | {"cop_dhw": 5.0, "setpoint_c": 52.0, "cooling_rate_k_per_hour": 6.0}
    with caplog.at_level(logging.WARNING, logger="mimirheim.solver"):
        case = _solve("combi", config, {"current_temp_c": 51.0, "heat_needed_kwh": 40.0}, [0.3] * 8)
    assert_valid(case)
    # Six steps of 3 kWh, where the warning counts on five.
    assert sum(case.internal("dev", "space_heating_kw")) == pytest.approx(4.0 * 6)
    [demand] = [r.getMessage() for r in caplog.records if "heat demand" in r.getMessage()]
    assert "40.0" in demand and "at most 15.0 kWh" in demand
    assert "with every limit kept" in demand
    assert "is planned" not in demand


# --- Storage ------------------------------------------------------------------


def test_a_battery_far_below_its_minimum_charges_at_full_power() -> None:
    case = _solve("battery", _BATTERY, {"soc_kwh": 0.5})
    assert _soc(case)[:2] == [1.5, 2.5] and _soc(case)[2] >= 3.0
    assert_valid(arbitrated(case))


def test_a_battery_above_its_capacity_discharges_at_full_power() -> None:
    case = _solve("battery", _BATTERY, {"soc_kwh": 11.5}, prices=[-1.0] * 8)
    assert _soc(case)[:2] == [10.5, 10.0]
    assert_valid(arbitrated(case))


@pytest.mark.parametrize("start", [0.2, 11.0])
@pytest.mark.parametrize(
    "fields",
    [
        {
            "reduce_charge_above_soc_kwh": 8.0,
            "reduce_charge_min_kw": 0.1,
            "reduce_discharge_below_soc_kwh": 5.0,
            "reduce_discharge_min_kw": 0.1,
        },
        {"min_charge_kw": 1.5, "min_discharge_kw": 1.0},
        {"optimal_lower_soc_kwh": 5.0, "soc_low_penalty_eur_per_kwh_h": 0.1},
        {
            "charge_segments": None,
            "discharge_segments": None,
            "charge_efficiency_curve": [
                {"power_kw": p, "efficiency": e} for p, e in ((0.0, 0.8), (2.0, 0.95), (4.0, 0.9))
            ],
            "discharge_efficiency_curve": [
                {"power_kw": p, "efficiency": e} for p, e in ((0.0, 0.8), (2.0, 0.95), (4.0, 0.9))
            ],
        },
    ],
    ids=["derated", "minimum-power", "preferred-minimum", "curve"],
)
def test_a_battery_recovers_with_every_other_setting(fields: dict[str, Any], start: float) -> None:
    config = {key: value for key, value in (_BATTERY | fields).items() if value is not None}
    case = _solve("battery", config, {"soc_kwh": start})
    assert_valid(arbitrated(case))


@pytest.mark.parametrize("strategy", ["minimize_cost", "minimize_consumption", "balanced"])
@pytest.mark.parametrize("start", [0.5, 11.5])
def test_a_battery_recovers_with_every_strategy(start: float, strategy: str) -> None:
    case = _solve("battery", _BATTERY, {"soc_kwh": start}, strategy=strategy)
    assert_valid(arbitrated(case))


@pytest.mark.parametrize("start", [0.5, 11.5])
def test_a_hybrid_inverter_recovers(start: float) -> None:
    derating = {
        "reduce_charge_above_soc_kwh": 8.0,
        "reduce_charge_min_kw": 0.1,
        "reduce_discharge_below_soc_kwh": 5.0,
        "reduce_discharge_min_kw": 0.1,
        "optimal_lower_soc_kwh": 5.0,
        "soc_low_penalty_eur_per_kwh_h": 0.1,
    }
    case = _solve("hybrid", _HYBRID | derating, {"soc_kwh": start})
    assert _soc(case)[0] == (1.5 if start < 3.0 else 10.5)
    assert_valid(arbitrated(case))


_CAR = {"capacity_kwh": 40.0, "min_soc_kwh": 4.0, "charge_segments": _FOUR_KW}


def test_a_car_below_its_minimum_charges_as_soon_as_its_window_opens() -> None:
    state = {"soc_kwh": 2.0, "available": True, "window_earliest": T0 + timedelta(minutes=30)}
    case = _solve("car", _CAR, state)
    assert _soc(case)[:4] == [2.0, 2.0, 3.0, 4.0]
    assert_valid(arbitrated(case))


@pytest.mark.parametrize("v2h", [False, True])
def test_a_car_above_its_capacity_gives_a_schedule(v2h: bool) -> None:
    config = _CAR | {
        "discharge_segments": _FOUR_KW if v2h else [],
        "min_charge_kw": 1.4,
        "reduce_charge_above_soc_kwh": 30.0,
        "reduce_charge_min_kw": 0.1,
    }
    case = _solve("car", config, {"soc_kwh": 41.0, "available": True})
    assert _soc(case)[0] == (40.0 if v2h else 41.0)
    assert_valid(arbitrated(case))


# --- When the rest of the house is in the way ---------------------------------


def test_a_full_battery_that_may_not_export_recovers_through_the_load() -> None:
    # The load of 0.5 kW takes 0.125 kWh per step.
    case = _solve(
        "battery",
        _BATTERY,
        {"soc_kwh": 10.2},
        sections={"constraints": {"max_export_kw": 0.0}},
    )
    assert _soc(case)[0] == 10.075 and _soc(case)[1] <= 10.0
    assert_valid(arbitrated(case))


def test_an_empty_battery_without_any_supply_waits() -> None:
    case = _solve(
        "battery",
        _BATTERY,
        {"soc_kwh": 1.0},
        load=0.0,
        sections={"grid": {"import_limit_kw": 0.0, "export_limit_kw": 5.0}},
    )
    assert _soc(case) == [1.0] * 16


def test_two_batteries_that_must_move_in_opposite_directions_take_turns() -> None:
    config = household(
        batteries={"low": _BATTERY, "high": _BATTERY}, solver={"threads": 1}
    )
    states = {"low": {"soc_kwh": 1.0}, "high": {"soc_kwh": 11.0}}
    case = solve(config, bundle(12, battery_inputs=states))
    last = case.result.schedule[4].devices
    assert (last["low"].soc_kwh or 0.0) >= 3.0 - 1e-4
    assert (last["high"].soc_kwh or 99.0) <= 10.0 + 1e-4


# --- When the solver does not finish the fastest recovery ---------------------


class _PoorRecovery:
    """Makes the solve for the fastest recovery end early, with the slowest plan there is.

    It asks the solver for the largest shortfall instead of the smallest, so the plan is
    the same in every run. Every solve counts as if it took its whole time limit.
    """

    def __init__(
        self,
        monkeypatch: pytest.MonkeyPatch,
        *,
        check_finds_nothing: bool = False,
        first_attempt_fails: bool = False,
    ) -> None:
        self.now = 0.0
        # The solves of each attempt: every attempt makes its own backend.
        self.solves: dict[int, int] = {}
        backends: list[HighsSolverBackend] = []
        real = HighsSolverBackend.solve

        def solve(
            backend: HighsSolverBackend, time_limit_seconds: float = 59.0, **options: Any
        ) -> str:
            if backend not in backends:
                backends.append(backend)
            attempt = len(backends)
            self.solves[attempt] = count = self.solves.get(attempt, 0) + 1
            self.now += time_limit_seconds
            if first_attempt_fails and attempt == 1:
                return "infeasible"
            if count == 1:
                backend._maximize = True
                assert real(backend, **options) == "optimal"
                backend._maximize = False
                return "feasible"
            status = real(backend, **options)
            if check_finds_nothing and count == 2:
                backend._plan = None
                backend.last_status_proved_infeasible = False
                return "infeasible"
            return status

        monkeypatch.setattr(HighsSolverBackend, "solve", solve)
        monkeypatch.setattr(time, "monotonic", lambda: self.now)


@pytest.mark.parametrize("strategy", ["minimize_cost", "minimize_consumption", "balanced"])
@pytest.mark.parametrize(
    ("kind", "config", "state"),
    [
        ("boiler", _TANK, {"current_temp_c": 48.2}),
        ("combi", _COMBI, {"current_temp_c": 48.2, "heat_needed_kwh": 6.0}),
        ("space", _SPACE, {"heat_needed_kwh": 0.0, "current_indoor_temp_c": 15.0}),
        ("battery", _BATTERY, {"soc_kwh": 0.5}),
    ],
)
def test_an_unfinished_recovery_does_not_slow_a_device_down(
    kind: str,
    config: dict[str, Any],
    state: dict[str, Any],
    strategy: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    solver = _PoorRecovery(monkeypatch)
    case = _solve(kind, config, state, strategy=strategy)
    assert_valid(arbitrated(case))
    assert list(solver.solves) == [1]
    assert solver.now <= 59.0


def test_a_tank_that_has_recovered_stays_warm_after_an_unfinished_recovery() -> None:
    """The fault of the benchmark ``cold_combi_tank_winter_48h``, in a small house."""
    # 49.2 C is above 50 C after two steps. Each step costs 0.5 C, so the tank needs
    # heat again in the expensive steps.
    with pytest.MonkeyPatch.context() as monkeypatch:
        _PoorRecovery(monkeypatch)
        case = _solve("boiler", _TANK, {"current_temp_c": 49.2}, prices=[0.05] * 2 + [0.9] * 14)
    temperature, temperatures = 49.2, []
    for kw in _power(case):
        temperature += -0.5 + (1.0 if kw else 0.0)
        temperatures.append(round(temperature, 3))
    assert min(temperatures[1:]) >= 50.0


@pytest.mark.parametrize("check_finds_nothing", [False, True], ids=["proof", "no-time"])
def test_an_unfinished_recovery_gives_a_schedule_when_the_house_is_in_the_way(
    check_finds_nothing: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The load leaves no room for the boiler in step 1, so it cannot do its best."""
    solver = _PoorRecovery(monkeypatch, check_finds_nothing=check_finds_nothing)
    case = _solve("boiler", _TANK, {"current_temp_c": 48.2}, load=[0.5, 7.0] + [0.5] * 14)
    assert len(case.result.schedule) == 16
    assert _power(case)[1] == 0.0
    # The first attempt gives it, so every other limit is still hard.
    assert list(solver.solves) == [1]


def test_a_device_in_the_way_does_not_slow_the_others_down(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The boiler cannot run in step 0, also with help. The battery can still charge at once."""
    _PoorRecovery(monkeypatch)
    case = _solve(
        "battery",
        _BATTERY | {"charge_segments": [{"power_max_kw": 3.0, "efficiency": 1.0}]},
        {"soc_kwh": 1.5},
        load=[7.0] + [0.5] * 15,
        sections={
            "grid": {"import_limit_kw": 10.9, "export_limit_kw": 10.0},
            "thermal_boilers": {"tank": _TANK | {"elec_power_kw": 8.0, "cop": 0.5}},
        },
        thermal_boiler_inputs={"tank": {"current_temp_c": 48.2}},
    )
    assert _soc(case)[:2] == [2.25, 3.0]
    assert case.result.schedule[0].devices["tank"].kw == 0.0


def test_a_recovery_with_a_proof_needs_no_further_solve(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []
    real = HighsSolverBackend.solve

    def solve(backend: HighsSolverBackend, *limit: float, **options: Any) -> str:
        calls.append(real(backend, *limit, **options))
        return calls[-1]

    monkeypatch.setattr(HighsSolverBackend, "solve", solve)
    _solve("boiler", _TANK, {"current_temp_c": 48.2})
    assert calls == ["optimal", "optimal"]


@pytest.mark.parametrize("strategy", ["minimize_cost", "minimize_consumption", "balanced"])
def test_an_unfinished_recovery_in_the_second_attempt_stays_in_the_time_limit(
    strategy: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The car cannot be charged in time, so its target gives way. The tank does not."""
    solver = _PoorRecovery(monkeypatch, first_attempt_fails=True)
    case = _solve(
        "boiler",
        _TANK,
        {"current_temp_c": 48.2},
        strategy=strategy,
        sections={"ev_chargers": {"car": _CAR}},
        ev_inputs={
            "car": {
                "soc_kwh": 10.0,
                "available": True,
                "window_latest": T0 + timedelta(hours=2),
                "target_soc_kwh": 30.0,
            }
        },
    )
    assert list(solver.solves) == [1, 2]
    assert _power(case)[:4] == [-4.0] * 4
    assert solver.now <= 59.0 * (1 + 1e-9)


def test_an_unfinished_recovery_leaves_the_second_attempt_its_time(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A full charge that is due needs one more solve, and minimize_consumption two."""
    solver = _PoorRecovery(monkeypatch)
    ratchet = {"enabled": True, "target_pct": 97.0, "hold_hours": 0.0}
    case = _solve(
        "battery",
        _BATTERY | {"soc_ratchet": ratchet},
        {"soc_kwh": 0.5, "last_full_utc": T0 - timedelta(days=30)},
        strategy="minimize_consumption",
    )
    assert_valid(arbitrated(case))
    # The recovery, the check, the full charge, and two for the strategy.
    assert solver.solves == {1: 5}
    assert solver.now <= 59.0 * 2 / 3 + 1e-6


# --- Limits stay hard ---------------------------------------------------------


def test_a_small_gain_does_not_idle_a_battery_that_must_recover() -> None:
    case = _solve("battery", _BATTERY, {"soc_kwh": 0.5})
    idle = idle_version(case)
    assert not idle.result.dispatch_suppressed
    assert_valid(arbitrated(idle))
