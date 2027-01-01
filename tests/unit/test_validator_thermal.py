"""Tests for the TB, SH, BTM and CHP rules of the validator.

Every rule is shown to fail on a schedule that breaks only that rule. The
schedules are written by hand, so these tests do not depend on the solver. The
last tests validate solved schedules, to show that the rules accept what the
solver is meant to produce.

The numbers are chosen so that temperatures can be followed by hand:

- The tank holds 1 kWh per degree and may be between 50 and 60 C. It gains 1 C
  in a step at 4 kW, and always loses 0.5 C.
- The house holds 2 kWh per degree and may be between 19 and 21 C. It is 10 C
  outside, and each step the house loses a tenth of the difference. A step at
  16 kW of heat adds 2 C.
"""

import random
from dataclasses import replace
from typing import Any

import pytest

from mimirheim.config.schema import MimirheimConfig
from mimirheim.core.bundle import SolveBundle
from mimirheim.core.model_builder import build_and_solve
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

# Per device type: its section in the configuration, and its inputs in the bundle.
_SECTIONS = {
    "thermal_boiler": ("thermal_boilers", "thermal_boiler_inputs"),
    "space_heating_hp": ("space_heating_hps", "space_heating_inputs"),
    "combi_heat_pump": ("combi_heat_pumps", "combi_hp_inputs"),
}


def _inputs(
    kind: str, steps: int, config: dict[str, Any], state: dict[str, Any], **fields: Any
) -> tuple[MimirheimConfig, SolveBundle]:
    """A household with one thermal device, called ``dev``."""
    section, inputs = _SECTIONS[kind]
    if "building_thermal" in config:
        state = {"outdoor_temp_forecast_c": [10.0] * steps} | state
    return (
        household(**{section: {"dev": config}}, solver={"threads": 1}),
        bundle(steps, **{inputs: {"dev": state}}, **fields),
    )


def _case(
    kind: str,
    kw: list[float],
    config: dict[str, Any],
    state: dict[str, Any],
    internals: dict[str, list[float]] | None = None,
) -> Case:
    """The device draws ``kw`` per step, all from the grid."""
    household_config, inputs = _inputs(kind, len(kw), config, state)
    return Case(
        config=household_config,
        bundle=inputs,
        result=schedule(kw, {"dev": (kind, [-p for p in kw], None)}),
        internals={("dev", name): values for name, values in (internals or {}).items()},
    )


# --- TB: thermal boiler -----------------------------------------------------


def _boiler(kw: list[float], start: float = 55.0, **config: Any) -> Case:
    return _case("thermal_boiler", kw, _TANK | config, {"current_temp_c": start})


def test_a_correct_boiler_schedule_has_no_violations() -> None:
    assert check(_boiler([0.0, 4.0, 4.0, 0.0], min_run_steps=2)) == []


@pytest.mark.parametrize("kw", [3.9, 0.1, 4.1])
def test_tb_01_power_is_not_zero_or_rated(kw: float) -> None:
    assert_breaks(_boiler([4.0, kw]), "TB-01", step=1, device="dev")


@pytest.mark.parametrize(
    ("start", "kw"),
    [
        (50.9, [0.0, 0.0]),  # 50.4, 49.9
        (59.1, [4.0, 4.0]),  # 59.6, 60.1
    ],
)
def test_tb_02_tank_leaves_its_range(start: float, kw: list[float]) -> None:
    towards_the_middle = [4.0 - p for p in kw]
    assert check(_boiler(towards_the_middle, start)) == []
    assert check(_boiler(kw[:1], start)) == []
    assert_breaks(_boiler(kw, start), "TB-02", step=1, device="dev")


def test_tb_02_counts_the_coefficient_of_performance() -> None:
    # At 2 kW with a COP of 2 the tank gains 1 C, as it does at 4 kW without one.
    heat_pump = {"elec_power_kw": 2.0, "cop": 2.0}
    assert check(_boiler([2.0, 0.0], 59.5, **heat_pump)) == []
    assert_breaks(_boiler([2.0, 0.0], 59.6, **heat_pump), "TB-02", step=0, device="dev")


@pytest.mark.parametrize(
    ("start", "kw"),
    [(49.2, [4.0, 4.0, 4.0, 0.0]), (60.8, [0.0, 0.0, 0.0, 4.0]), (40.0, [4.0, 4.0]), (70.0, [0.0, 0.0])],
)
def test_tb_02_a_tank_outside_its_range_may_recover(start: float, kw: list[float]) -> None:
    assert check(_boiler(kw, start)) == []


def test_tb_02_a_tank_that_cannot_stay_warm_is_as_little_too_cold_as_possible() -> None:
    # It loses 2 C in a step and gains 1 C, so heat in every step is the best.
    fast = {"cooling_rate_k_per_hour": 8.0}
    assert check(_boiler([4.0] * 4, 50.5, **fast)) == []
    assert_breaks(_boiler([4.0, 4.0, 0.0, 4.0], 50.5, **fast), "TB-02", step=None, device="dev")


def test_tb_02_a_tank_that_can_stay_warm_may_not_be_too_cold() -> None:
    # Heat in step 0 is enough, also without room on the connection later.
    assert_breaks(_boiler([0.0, 0.0, 4.0], 50.9), "TB-02", step=1, device="dev")


def test_tb_02_a_small_connection_excuses_a_cold_tank() -> None:
    assert check(_on_connection(_boiler([0.0] * 4, 50.6), 3.0)) == []


def test_tb_02_a_tank_is_not_heated_above_its_setpoint_to_stay_warm() -> None:
    # A step of heat adds 10 C, and the range is 1 C.
    small = {"volume_liters": 360 / 4.186, "setpoint_c": 51.0}
    assert check(_boiler([0.0] * 4, 50.2, **small)) == []
    assert_breaks(_boiler([4.0, 0.0, 0.0, 0.0], 50.2, **small), "TB-02", step=0, device="dev")


def _in_the_sun(kw: list[float], sun_kw: list[float], export_kw: float = 2.0, **panels: Any) -> Case:
    """Heat a tank that cools by 0.1 C in a step, in a house that exports ``export_kw`` at most.

    The water starts at 50.15 C, so after two steps it is 0.05 C too cold. Heat adds 1 C
    and the tank is full at 50.9 C, so heat fits only once, and not before step 2.
    """
    tank = _TANK | {"cooling_rate_k_per_hour": 0.4, "setpoint_c": 50.9}
    return Case(
        config=household(
            grid={"import_limit_kw": 10.0, "export_limit_kw": export_kw},
            thermal_boilers={"dev": tank},
            pv_arrays={"roof": {"max_power_kw": 10.0} | panels},
        ),
        bundle=bundle(
            len(kw),
            thermal_boiler_inputs={"dev": {"current_temp_c": 50.15}},
            pv_forecast=sun_kw,
            pv_forecasts={"roof": sun_kw},
        ),
        result=schedule(
            [p - s for p, s in zip(kw, sun_kw, strict=True)],
            {"dev": ("thermal_boiler", [-p for p in kw], None), "roof": ("pv", sun_kw, None)},
        ),
    )


def test_tb_02_a_tank_may_be_too_cold_to_keep_the_power_within_the_limit() -> None:
    """Heat in step 2 would be better for the tank, but leaves 4 kW too much sun in step 3."""
    late = [0.0, 0.0, 0.0, 4.0]
    assert check(_in_the_sun(late, [0.0, 0.0, 0.0, 6.0])) == []
    assert_breaks(_in_the_sun(late, [0.0] * 4), "TB-02", step=None, device="dev")
    assert_breaks(_in_the_sun(late, [0.0, 0.0, 0.0, 6.0], 6.0), "TB-02", step=None, device="dev")


def test_tb_02_a_tank_may_not_be_colder_for_the_same_power_above_the_limit() -> None:
    """Heat takes away 4 kW of the sun in step 2 or in step 3, and step 2 is better."""
    sun = [0.0, 0.0, 6.0, 6.0]
    assert check(_in_the_sun([0.0, 0.0, 4.0, 0.0], sun)) == []
    assert_breaks(_in_the_sun([0.0, 0.0, 0.0, 4.0], sun), "TB-02", step=None, device="dev")


@pytest.mark.parametrize(
    "panels",
    [
        {"capabilities": {"power_limit": True}},
        {"capabilities": {"on_off": True}},
        {"production_stages": [0.0, 2.0, 6.0]},
    ],
)
def test_tb_02_panels_that_can_give_less_are_no_reason_for_a_cold_tank(panels: dict[str, Any]) -> None:
    late = _in_the_sun([0.0, 0.0, 0.0, 4.0], [0.0, 0.0, 0.0, 6.0], **panels)
    assert "TB-02" in {v.rule for v in check(late)}


def test_tb_02_a_battery_that_can_give_less_is_no_reason_for_a_cold_tank() -> None:
    """The house may not export, and the battery gives the heat of step 3. Step 2 is better."""
    kw = [0.0, 0.0, 0.0, 4.0]
    case = Case(
        config=household(
            grid={"import_limit_kw": 10.0, "export_limit_kw": 0.0},
            thermal_boilers={"dev": _TANK | {"cooling_rate_k_per_hour": 0.4, "setpoint_c": 50.9}},
            batteries={
                "battery": {
                    "capacity_kwh": 10.0,
                    "charge_segments": [{"power_max_kw": 5.0, "efficiency": 1.0}],
                    "discharge_segments": [{"power_max_kw": 5.0, "efficiency": 1.0}],
                }
            },
        ),
        bundle=bundle(
            4,
            thermal_boiler_inputs={"dev": {"current_temp_c": 50.15}},
            battery_inputs={"battery": {"soc_kwh": 5.0}},
        ),
        result=schedule(
            [0.0] * 4,
            {
                "dev": ("thermal_boiler", [-p for p in kw], None),
                "battery": ("battery", kw, [5.0, 5.0, 5.0, 4.0]),
            },
        ),
    )
    assert "TB-02" in {v.rule for v in check(case)}


def test_tb_02_heat_that_would_run_too_short_is_not_asked_for() -> None:
    """A load leaves room only in step 1 and from step 3, and a run takes two steps."""
    kw, load = [0.0, 0.0, 0.0, 4.0, 4.0], [5.0, 0.0, 5.0, 0.0, 0.0]

    def case(min_run_steps: int) -> Case:
        tank = _TANK | {"min_run_steps": min_run_steps}
        return Case(
            config=household(
                grid={"import_limit_kw": 5.0, "export_limit_kw": 5.0},
                thermal_boilers={"dev": tank},
                static_loads={"load": {}},
            ),
            bundle=bundle(
                5,
                thermal_boiler_inputs={"dev": {"current_temp_c": 50.9}},
                base_load_forecast=load,
                static_load_forecasts={"load": load},
            ),
            result=schedule(
                [a + b for a, b in zip(kw, load, strict=True)],
                {
                    "dev": ("thermal_boiler", [-p for p in kw], None),
                    "load": ("static_load", [-p for p in load], None),
                },
            ),
        )

    assert check(case(min_run_steps=2)) == []
    assert_breaks(case(min_run_steps=0), "TB-02", step=1, device="dev")


def test_tb_02_a_tank_that_cannot_recover_is_not_blamed() -> None:
    assert check(_boiler([0.0, 0.0], 61.0, cooling_rate_k_per_hour=0.0)) == []
    assert check(_boiler([4.0, 4.0], 45.0, cooling_rate_k_per_hour=8.0)) == []


@pytest.mark.parametrize(
    ("start", "kw", "step"),
    [
        (45.0, [4.0, 0.0], 1),  # too cold and not heated
        (65.0, [0.0, 4.0], 1),  # too hot and heated
        (49.6, [4.0, 0.0], 1),  # leaves its range again
    ],
)
def test_tb_02_a_tank_outside_its_range_must_recover(
    start: float, kw: list[float], step: int
) -> None:
    assert_breaks(_boiler(kw, start), "TB-02", step=step, device="dev")


@pytest.mark.parametrize(
    ("kw", "step"),
    [
        ([4.0, 4.0, 0.0, 0.0, 0.0], 0),  # also from step 0
        ([0.0, 4.0, 4.0, 0.0, 0.0], 1),
        ([4.0, 4.0, 4.0, 0.0, 4.0, 0.0], 4),
    ],
)
def test_tb_03_run_is_shorter_than_the_minimum(kw: list[float], step: int) -> None:
    assert check(_boiler(kw, min_run_steps=0)) == []
    assert_breaks(_boiler(kw, min_run_steps=3), "TB-03", step=step, device="dev")


@pytest.mark.parametrize("kw", [[0.0, 0.0, 0.0, 4.0], [0.0, 0.0, 4.0, 4.0], [4.0], [0.0, 0.0]])
def test_tb_03_the_end_of_the_horizon_may_cut_a_run_short(kw: list[float]) -> None:
    assert check(_boiler(kw, min_run_steps=3)) == []


def test_tb_03_a_full_tank_may_end_a_run() -> None:
    # Two steps make it 59.4 and 59.9 C, and a third would make it 60.4 C.
    assert check(_boiler([4.0, 4.0, 0.0, 0.0], 58.9, min_run_steps=4)) == []


@pytest.mark.parametrize(
    ("start", "kw", "step"),
    [
        (58.0, [4.0, 4.0, 0.0, 0.0], 0),  # 59.0 C, and a third step makes it 59.5 C
        (52.0, [4.0, 0.0, 0.0, 0.0], 0),
        (58.9, [4.0, 4.0, 0.0, 0.0, 4.0, 0.0], 4),  # full, then 59.4 C and not full
    ],
)
def test_tb_03_a_run_may_not_end_early_below_the_setpoint(
    start: float, kw: list[float], step: int
) -> None:
    assert_breaks(_boiler(kw, start, min_run_steps=4), "TB-03", step=step, device="dev")


# --- SH: space heating heat pump --------------------------------------------

# Gives 8 kW of heat, so 2 kWh in a step.
_ON_OFF = {"elec_power_kw": 2.0, "cop": 4.0, "min_run_steps": 0}
# Gives 8 kW of heat at 2 kW and 15 kW at 5 kW.
_STAGES = [
    {"elec_kw": 0.0, "cop": 0.0},
    {"elec_kw": 2.0, "cop": 4.0},
    {"elec_kw": 5.0, "cop": 3.0},
]
_STAGED = {"stages": _STAGES, "min_run_steps": 0}


def _heat_pump(kw: list[float], needed: float, config: dict[str, Any], **fields: Any) -> Case:
    return _case("space_heating_hp", kw, config | fields, {"heat_needed_kwh": needed})


def test_sh_01_heat_demand_is_not_met() -> None:
    assert check(_heat_pump([2.0, 0.0, 2.0], 4.0, _ON_OFF)) == []
    assert_breaks(_heat_pump([2.0, 0.0, 2.0], 4.1, _ON_OFF), "SH-01", step=None, device="dev")


def test_sh_05_a_demand_out_of_reach_takes_all_the_heat_there_is() -> None:
    # Two steps give at most 4 kWh.
    assert check(_heat_pump([2.0, 2.0], 9.0, _ON_OFF)) == []
    assert_breaks(_heat_pump([2.0, 0.0], 9.0, _ON_OFF), "SH-05", step=None, device="dev")
    assert_breaks(_heat_pump([2.0, 0.0], 4.0, _ON_OFF), "SH-01", step=None, device="dev")


def _on_connection(case: Case, import_limit_kw: float) -> Case:
    """Return the same schedule in a house with another connection."""
    grid = case.config.grid.model_copy(update={"import_limit_kw": import_limit_kw})
    return replace(case, config=case.config.model_copy(update={"grid": grid}))


def test_sh_13_a_demand_that_does_not_fit_gets_what_fits() -> None:
    # The heat pump of 2 kW gives 2 kWh in a step. Nothing fits on 1 kW.
    idle = _heat_pump([0.0, 0.0, 0.0], 5.0, _ON_OFF)
    assert_breaks(idle, "SH-01", step=None, device="dev")
    assert check(_on_connection(idle, 1.0)) == []


def test_sh_13_not_all_that_fits_is_given() -> None:
    """In step 0 a load leaves no room, so two of the three steps fit."""

    def case(kw: list[float]) -> Case:
        config, inputs = _inputs("space_heating_hp", 3, _ON_OFF, {"heat_needed_kwh": 5.0})
        config = household(
            grid={"import_limit_kw": 3.0, "export_limit_kw": 3.0},
            space_heating_hps={"dev": _ON_OFF},
            static_loads={"load": {}},
        )
        load = [2.0, 1.0, 1.0]
        devices = {
            "dev": ("space_heating_hp", [-p for p in kw], None),
            "load": ("static_load", [-p for p in load], None),
        }
        return Case(
            config=config,
            bundle=inputs.model_copy(update={"base_load_forecast": load}),
            result=schedule([a + b for a, b in zip(kw, load, strict=True)], devices),
        )

    assert check(case([0.0, 2.0, 2.0])) == []
    assert_breaks(case([0.0, 2.0, 0.0]), "SH-13", step=None, device="dev")


def test_sh_01_interpolates_the_heat_between_stages() -> None:
    # Halfway 2 and 5 kW it gives (8 + 15) / 2 = 11.5 kW, so 2.875 kWh. Using
    # the average COP would give 12.25 kW.
    assert check(_heat_pump([3.5, 5.0], 2.875 + 3.75, _STAGED)) == []
    assert_breaks(
        _heat_pump([3.5, 5.0], 2.875 + 3.76, _STAGED), "SH-01", step=None, device="dev"
    )


@pytest.mark.parametrize("config", [_ON_OFF, _STAGED])
def test_sh_04_runs_without_heat_demand(config: dict[str, Any]) -> None:
    assert check(_heat_pump([0.0, 0.0], 0.0, config)) == []
    assert_breaks(_heat_pump([0.0, 2.0], 0.0, config), "SH-04", step=1, device="dev")


@pytest.mark.parametrize(
    ("config", "kw"),
    [
        (_ON_OFF, 2.1),
        (_ON_OFF, 1.9),
        (_STAGED, 5.1),
        (_STAGED, 1.9),  # below the lowest stage it cannot run
    ],
)
def test_sh_02_power_that_the_heat_pump_does_not_have(config: dict[str, Any], kw: float) -> None:
    assert check(_heat_pump([2.0, 2.0], 1.0, config)) == []
    assert_breaks(_heat_pump([2.0, kw], 1.0, config), "SH-02", step=1, device="dev")


def test_sh_02_accepts_power_between_stages() -> None:
    assert check(_heat_pump([2.0, 3.3, 5.0, 0.0], 1.0, _STAGED)) == []


@pytest.mark.parametrize("config", [_ON_OFF, _STAGED])
def test_sh_03_run_is_shorter_than_the_minimum(config: dict[str, Any]) -> None:
    three = config | {"min_run_steps": 3}
    assert check(_heat_pump([2.0, 2.0, 2.0, 0.0, 2.0], 1.0, three)) == []
    assert_breaks(_heat_pump([2.0, 2.0, 0.0, 0.0], 1.0, three), "SH-03", step=0, device="dev")
    assert_breaks(_heat_pump([0.0, 2.0, 0.0, 0.0], 1.0, three), "SH-03", step=1, device="dev")


# --- BTM: building thermal model --------------------------------------------


def _room(kw: list[float], start: float, **state: Any) -> Case:
    config = _ON_OFF | {"elec_power_kw": 4.0, "building_thermal": _HOUSE}
    state = {"heat_needed_kwh": 0.0, "current_indoor_temp_c": start} | state
    return _case("space_heating_hp", kw, config, state)


@pytest.mark.parametrize(
    ("start", "good", "bad"),
    [
        (20.0, [4.0, 0.0, 4.0], [4.0, 0.0, 0.0]),  # 21.0, 19.9 and then 20.91 or 18.91
        (20.0, [0.0, 4.0, 0.0], [0.0, 4.0, 4.0]),  # 19.0, 20.1 and then 19.09 or 21.09
    ],
)
def test_btm_01_room_leaves_its_comfort_band(
    start: float, good: list[float], bad: list[float]
) -> None:
    assert check(_room(good, start)) == []
    assert_breaks(_room(bad, start), "BTM-01", step=2, device="dev")


def test_btm_01_follows_the_outdoor_forecast() -> None:
    # At 20 C outside a room of 20 C stays as it is, and a step later it cools by 1 C.
    warm = {"outdoor_temp_forecast_c": [20.0, 10.0, 10.0, 10.0]}
    assert check(_room([0.0, 0.0], 20.0, **warm)) == []
    assert_breaks(_room([0.0, 0.0, 0.0], 20.0, **warm), "BTM-01", step=2, device="dev")


def test_btm_01_counts_the_heat_of_a_stage() -> None:
    # 15 kW of heat adds 1.875 C.
    config = _STAGED | {"building_thermal": _HOUSE}
    state = {"heat_needed_kwh": 0.0, "current_indoor_temp_c": 20.12}
    assert check(_case("space_heating_hp", [5.0], config, state)) == []
    state["current_indoor_temp_c"] = 20.2
    case = _case("space_heating_hp", [5.0], config, state)
    assert_breaks(case, "BTM-01", step=0, device="dev")


def test_btm_08_a_room_misses_its_band_by_as_little_as_possible() -> None:
    # A step of heat adds 2 C. At -20 C the room loses 4 C in the first step.
    frost = {"outdoor_temp_forecast_c": [-20.0] * 3}
    assert check(_room([4.0] * 3, 20.0, **frost)) == []
    assert_breaks(_room([4.0, 0.0, 4.0], 20.0, **frost), "BTM-08", step=None, device="dev")
    # At 41 C it gains 2.1 C in the first step. Without heat it is then too warm.
    hot = {"outdoor_temp_forecast_c": [41.0] * 3}
    assert check(_room([0.0] * 3, 20.0, **hot)) == []
    assert_breaks(_room([0.0, 0.0, 4.0], 20.0, **hot), "BTM-08", step=None, device="dev")


def test_btm_08_a_room_is_not_overheated_before_frost() -> None:
    """That would make up for frost, but it breaks a limit that can be kept."""
    frost = {"outdoor_temp_forecast_c": [20.0, 20.0, -60.0, -60.0]}
    # 21.0 C is the most that fits: one step of heat from 20 C would give 22 C.
    assert check(_room([0.0, 0.0, 4.0, 4.0], 20.0, **frost)) == []
    assert_breaks(_room([4.0, 0.0, 4.0, 4.0], 20.0, **frost), "BTM-08", step=0, device="dev")


def _room_in_the_sun(
    kw: list[float], sun_kw: list[float], *, export_kw: float = 2.0, highest: float = 21.0, **config: Any
) -> Case:
    """Heat a room of 20 C in a house that exports ``export_kw`` at most."""
    heat_pump = _ON_OFF | {"elec_power_kw": 4.0} | config
    return Case(
        config=household(
            grid={"import_limit_kw": 10.0, "export_limit_kw": export_kw},
            space_heating_hps={
                "dev": heat_pump | {"building_thermal": _HOUSE | {"comfort_max_c": highest}}
            },
            pv_arrays={"roof": {"max_power_kw": 10.0}},
        ),
        bundle=bundle(
            len(kw),
            space_heating_inputs={
                "dev": {
                    "heat_needed_kwh": 0.0,
                    "current_indoor_temp_c": 20.0,
                    "outdoor_temp_forecast_c": [10.0] * len(kw),
                }
            },
            pv_forecast=sun_kw,
            pv_forecasts={"roof": sun_kw},
        ),
        result=schedule(
            [p - s for p, s in zip(kw, sun_kw, strict=True)],
            {"dev": ("space_heating_hp", [-p for p in kw], None), "roof": ("pv", sun_kw, None)},
        ),
    )


def test_btm_01_a_room_may_be_too_cold_to_keep_the_power_within_the_limit() -> None:
    """Below 20.5 C heat fits only in step 1 or in step 2, and step 1 keeps the room warm.

    Without heat in step 2, that step has 4 kW too much sun.
    """
    late, sun = [0.0, 0.0, 4.0], [0.0, 0.0, 6.0]
    assert check(_room_in_the_sun(late, sun, highest=20.5)) == []
    for case in (
        _room_in_the_sun(late, [0.0] * 3, highest=20.5),
        _room_in_the_sun(late, sun, highest=20.5, export_kw=6.0),
    ):
        assert_breaks(case, "BTM-01", step=1, device="dev")


def test_btm_01_another_plan_can_keep_the_band_when_the_simple_one_costs_power() -> None:
    """Heat as soon as it fits is in steps 0 and 2, and leaves 4 kW too much sun in step 1.

    Heat in step 1 alone gives 19, 20.1 and 19.09 C.
    """
    sun = [0.0, 6.0, 0.0]
    assert check(_room_in_the_sun([0.0, 4.0, 0.0], sun)) == []
    assert_breaks(_room_in_the_sun([0.0, 4.0, 4.0], sun), "BTM-01", step=2, device="dev")


def test_btm_01_heat_that_would_run_too_short_is_not_asked_for() -> None:
    """Only heat in step 1 alone keeps the band without too much sun, see the test above."""
    sun = [0.0, 6.0, 0.0]
    case = _room_in_the_sun([0.0, 4.0, 4.0], sun, min_run_steps=2)
    assert "BTM-01" not in {v.rule for v in check(case)}


def test_btm_01_a_staged_heat_pump_can_keep_the_band_at_another_power() -> None:
    """It takes the sun of step 1 at 4 kW, which gives 19.68 C. Step 2 then needs heat too."""
    sun = [0.0, 6.0, 0.0]
    good = _room_in_the_sun([0.0, 4.0, 2.0], sun, stages=_STAGES, elec_power_kw=None, cop=None)
    assert check(good) == []
    bad = _room_in_the_sun([0.0, 4.0, 0.0], sun, stages=_STAGES, elec_power_kw=None, cop=None)
    assert_breaks(bad, "BTM-01", step=2, device="dev")


def test_btm_01_a_room_as_warm_as_the_simple_plan_passes_at_the_edge_of_the_tolerance() -> None:
    """At full power the room ends 0.999 mK too cold, and with 0.1 W less 1.025 mK."""
    config = _STAGED | {"building_thermal": _HOUSE}
    frost = {"outdoor_temp_forecast_c": [10.0, -16.63499]}
    state = {"heat_needed_kwh": 0.0, "current_indoor_temp_c": 20.0} | frost
    assert check(_case("space_heating_hp", [4.9999, 5.0], config, state)) == []
    case = _case("space_heating_hp", [4.9, 5.0], config, state)
    assert_breaks(case, "BTM-01", step=1, device="dev")


def test_btm_02_a_room_outside_its_band_must_recover() -> None:
    assert check(_room([4.0, 4.0], 15.0)) == []
    assert check(_room([0.0, 0.0], 25.0)) == []
    assert_breaks(_room([4.0, 0.0], 15.0), "BTM-02", step=1, device="dev")
    # It is as warm outside, so the room cannot cool. The heat pump must stay off.
    hot = {"outdoor_temp_forecast_c": [25.0, 25.0]}
    assert check(_room([0.0, 0.0], 25.0, **hot)) == []
    assert_breaks(_room([0.0, 4.0], 25.0, **hot), "BTM-02", step=1, device="dev")


# --- CHP: combined heat pump ------------------------------------------------

# Heats the tank by 1 C in a step, or gives 3 kWh of space heating.
_COMBI = _TANK | {"cop_dhw": 1.0, "cop_sh": 3.0, "min_run_steps": 0}


def _combi(
    water: list[float],
    space: list[float],
    *,
    kw: list[float] | None = None,
    start: float = 55.0,
    needed: float = 0.0,
    indoor: float | None = None,
    modes: list[str | None] | None = None,
    **config: Any,
) -> Case:
    """A combined heat pump with the given power for each use, in kW.

    ``kw`` is the published power, which is their sum unless it is given.
    ``modes`` is the published mode, which follows the uses unless it is given.
    """
    if indoor is not None:
        config["building_thermal"] = _HOUSE
    case = _case(
        "combi_heat_pump",
        kw or [w + s for w, s in zip(water, space, strict=True)],
        _COMBI | config,
        {"current_temp_c": start, "heat_needed_kwh": needed, "current_indoor_temp_c": indoor},
        {"hot_water_kw": water, "space_heating_kw": space},
    )
    return _with_modes(case, modes or _modes(water, space))


def _modes(water: list[float], space: list[float]) -> list[str | None]:
    """Return the mode that belongs to each step."""
    return ["dhw" if w else "sh" if s else "off" for w, s in zip(water, space, strict=True)]


def _with_modes(case: Case, modes: list[str | None]) -> Case:
    """Return a hand-written case with these published modes for its device."""
    steps = [
        step.model_copy(
            update={"devices": {"dev": step.devices["dev"].model_copy(update={"mode": mode})}}
        )
        for step, mode in zip(case.result.schedule, modes, strict=True)
    ]
    return replace(case, result=case.result.model_copy(update={"schedule": steps}))


def test_a_correct_combi_schedule_has_no_violations() -> None:
    assert check(_combi([4.0, 0.0, 0.0], [0.0, 4.0, 0.0], needed=3.0, min_run_steps=2)) == []


@pytest.mark.parametrize(
    ("water", "space", "kw"),
    [
        (4.0, 4.0, 4.0),  # both at once, published as one
        (4.0, 4.0, 8.0),
        (2.0, 2.0, 4.0),
        (3.0, 0.0, 3.0),  # not at its rated power
        (0.0, 0.0, 4.0),  # published power that heats nothing
        (0.0, 4.0, 0.0),  # heat without published power
    ],
)
def test_chp_01_not_one_use_at_rated_power(water: float, space: float, kw: float) -> None:
    case = _combi([0.0, water], [4.0, space], kw=[4.0, kw], needed=3.0)
    assert_breaks(case, "CHP-01", step=1, device="dev")


@pytest.mark.parametrize(
    ("start", "water"), [(50.9, [0.0, 0.0]), (59.1, [4.0, 4.0]), (45.0, [4.0, 0.0])]
)
def test_chp_02_tank_leaves_its_range(start: float, water: list[float]) -> None:
    assert_breaks(_combi(water, [0.0, 0.0], start=start), "CHP-02", step=1, device="dev")


def test_chp_02_space_heating_does_not_heat_the_tank() -> None:
    case = _combi([0.0, 0.0], [4.0, 4.0], start=50.9, needed=6.0)
    assert_breaks(case, "CHP-02", step=1, device="dev")


def test_chp_02_a_tank_that_cannot_stay_warm_goes_before_the_house() -> None:
    fast = {"start": 50.5, "needed": 6.0, "cooling_rate_k_per_hour": 8.0}
    assert check(_combi([4.0] * 3, [0.0] * 3, **fast)) == []
    late = _combi([4.0, 4.0, 0.0], [0.0, 0.0, 4.0], **fast)
    assert_breaks(late, "CHP-02", step=2, device="dev")


def test_chp_02_the_house_gets_the_steps_in_which_the_water_can_take_no_heat() -> None:
    small = {
        "start": 50.2, "needed": 6.0, "volume_liters": 360 / 4.186, "setpoint_c": 51.0
    }
    assert check(_combi([0.0] * 2, [4.0] * 2, **small)) == []
    assert_breaks(_combi([0.0] * 2, [4.0, 0.0], **small), "CHP-02", step=None, device="dev")


def test_chp_02_heat_demand_is_not_met() -> None:
    assert check(_combi([4.0, 0.0], [0.0, 4.0], needed=3.0)) == []
    case = _combi([4.0, 0.0], [0.0, 4.0], needed=3.1)
    assert_breaks(case, "CHP-02", step=None, device="dev")


def test_chp_02_a_demand_out_of_reach_takes_all_steps_that_water_does_not_need() -> None:
    # From 50.5 C the tank needs heat in the second step, which leaves one of two.
    fits = _combi([0.0, 4.0], [4.0, 0.0], start=50.5, needed=9.0)
    assert check(fits) == []
    lazy = _combi([4.0, 4.0], [0.0, 0.0], start=50.5, needed=9.0)
    assert_breaks(lazy, "CHP-02", step=None, device="dev")


def test_chp_02_a_tank_that_cools_fast_needs_its_heat_before_it_is_too_cold() -> None:
    # The tank loses 2 C in a step and gains 1 C. From 53 C, only heat in every step
    # keeps it at 50 C. From 54 C, the house gets one step of three.
    fast = {"needed": 9.0, "cooling_rate_k_per_hour": 8.0}
    assert check(_combi([4.0] * 3, [0.0] * 3, start=53.0, **fast)) == []
    assert check(_combi([0.0, 4.0, 4.0], [4.0, 0.0, 0.0], start=54.0, **fast)) == []
    for water in ([4.0] * 3, [0.0, 4.0, 4.0]):
        lazy = _combi(water, [0.0] * 3, start=54.0, **fast)
        assert_breaks(lazy, "CHP-02", step=None, device="dev")
    # A second step for the house leaves the tank at 49 C in the end.
    greedy = _combi([0.0, 0.0, 4.0], [4.0, 4.0, 0.0], start=54.0, **fast)
    assert_breaks(greedy, "CHP-02", step=2, device="dev")


def test_btm_02_the_house_waits_for_water_that_is_needed_later() -> None:
    cold = {"indoor": 15.0, "cooling_rate_k_per_hour": 8.0}
    assert check(_combi([4.0] * 3, [0.0] * 3, start=53.0, **cold)) == []
    lazy = _combi([4.0] * 3, [0.0] * 3, start=54.0, **cold)
    assert_breaks(lazy, "BTM-02", step=0, device="dev")


def test_chp_02_a_demand_that_does_not_fit_gets_what_fits() -> None:
    idle = _combi([0.0, 0.0], [0.0, 0.0], needed=3.0)
    assert_breaks(idle, "CHP-02", step=None, device="dev")
    assert check(_on_connection(idle, 1.0)) == []


def test_btm_02_the_house_waits_only_for_water_that_is_needed() -> None:
    cold = {"indoor": 15.0, "elec_power_kw": 4.0, "building_thermal": _HOUSE}
    assert check(_combi([4.0, 0.0], [0.0, 4.0], start=50.0, **cold)) == []
    assert_breaks(_combi([4.0, 0.0], [0.0, 4.0], start=55.0, **cold), "BTM-02", step=0, device="dev")


def test_a_heater_waits_when_the_connection_is_full() -> None:
    case = _boiler([0.0, 0.0], 45.0)
    assert_breaks(case, "TB-02", step=0, device="dev")
    assert check(_on_connection(case, 3.0)) == []


def test_chp_02_heats_the_house_without_heat_demand() -> None:
    assert_breaks(_combi([4.0, 0.0], [0.0, 4.0]), "CHP-02", step=1, device="dev")


def test_chp_03_run_is_shorter_than_the_minimum() -> None:
    # A change of use does not end a run.
    assert check(_combi([4.0, 0.0, 0.0], [0.0, 4.0, 0.0], needed=3.0, min_run_steps=2)) == []
    assert check(_combi([0.0, 0.0, 4.0], [0.0, 0.0, 0.0], min_run_steps=2)) == []
    case = _combi([4.0, 0.0, 0.0], [0.0, 4.0, 0.0], needed=3.0, min_run_steps=3)
    assert_breaks(case, "CHP-03", step=0, device="dev")


def test_chp_03_a_full_tank_may_end_a_run_when_the_house_needs_no_heat() -> None:
    assert check(_combi([4.0, 4.0, 0.0, 0.0], [0.0] * 4, start=58.9, min_run_steps=4)) == []
    case = _combi([4.0, 4.0, 0.0, 0.0], [0.0] * 4, start=58.0, min_run_steps=4)
    assert_breaks(case, "CHP-03", step=0, device="dev")


def test_chp_03_a_full_tank_does_not_end_a_run_while_the_house_needs_heat() -> None:
    # One step gives the house the 3 kWh it needs. It has to come before the end of the run.
    late = _combi([4.0, 4.0, 0.0, 0.0], [0.0, 0.0, 0.0, 4.0], start=58.9, needed=3.0, min_run_steps=4)
    assert_breaks(late, "CHP-03", step=0, device="dev")
    first = _combi([0.0, 4.0, 4.0, 0.0], [4.0, 0.0, 0.0, 0.0], start=59.4, needed=3.0, min_run_steps=4)
    assert check(first) == []


def test_chp_03_a_full_tank_does_not_end_a_run_while_the_room_can_take_heat() -> None:
    # A step of space heating adds 1.5 C, and the room may not pass 21 C.
    def case(indoor: float) -> Case:
        return _with_modes(_case(
            "combi_heat_pump",
            [4.0, 0.0],
            _COMBI | {"building_thermal": _HOUSE, "min_run_steps": 2},
            {
                "current_temp_c": 59.4,
                "heat_needed_kwh": 0.0,
                "current_indoor_temp_c": indoor,
                "outdoor_temp_forecast_c": [20.0, 20.0],
            },
            {"hot_water_kw": [4.0, 0.0], "space_heating_kw": [0.0, 0.0]},
        ), ["dhw", "off"])

    assert check(case(20.0)) == []
    assert_breaks(case(19.2), "CHP-03", step=0, device="dev")


@pytest.mark.parametrize(
    ("water", "space", "mode"),
    [
        (4.0, 0.0, "sh"),  # the wrong use
        (0.0, 4.0, "dhw"),
        (4.0, 0.0, "off"),  # runs, but says that it is off
        (0.0, 0.0, "dhw"),  # off, but says that it runs
        (0.0, 0.0, "sh"),
        (0.0, 0.0, None),  # a combined heat pump always has a mode
    ],
)
def test_chp_04_mode_differs_from_what_the_unit_does(
    water: float, space: float, mode: str | None
) -> None:
    case = _combi([0.0, water], [4.0, space], needed=3.0, modes=["sh", mode])
    assert_breaks(case, "CHP-04", step=1, device="dev")


def test_chp_04_only_a_combined_heat_pump_has_a_mode() -> None:
    case = _with_modes(_boiler([0.0, 0.0], 55.0), ["off", "off"])
    assert_breaks(case, "CHP-04", step=0, device="dev")


def test_btm_01_a_combi_heats_the_house_only_with_space_heating() -> None:
    # 12 kW of heat adds 1.5 C, so 20 C becomes 20.5 C, and then 19.45 C.
    assert check(_combi([0.0, 4.0], [4.0, 0.0], indoor=20.0)) == []
    case = _combi([4.0, 4.0], [0.0, 0.0], indoor=20.0)
    assert_breaks(case, "BTM-01", step=1, device="dev")


# --- Solved schedules -------------------------------------------------------

_PRICES = [0.30, 0.25, 0.10, 0.12, 0.40, 0.35, 0.08, 0.05, 0.30, 0.45, 0.20, 0.15]
_REAL_TANK = _TANK | {"volume_liters": 200.0, "elec_power_kw": 2.0, "cooling_rate_k_per_hour": 3.0}
_BIG_HOUSE = _HOUSE | {"thermal_capacity_kwh_per_k": 8.0, "heat_loss_coeff_kw_per_k": 0.3}
_MODELLED = {"building_thermal": _BIG_HOUSE}
_INDOOR = {"current_indoor_temp_c": 19.5, "heat_needed_kwh": 0.0}

_SOLVED: dict[str, tuple[str, dict[str, Any], dict[str, Any]]] = {
    "boiler": ("thermal_boiler", _REAL_TANK, {"current_temp_c": 51.0}),
    "boiler-minimum-run": (
        "thermal_boiler",
        _REAL_TANK | {"min_run_steps": 3},
        {"current_temp_c": 52.0},
    ),
    "on-off": ("space_heating_hp", _ON_OFF | {"min_run_steps": 3}, {"heat_needed_kwh": 9.0}),
    "staged": ("space_heating_hp", _STAGED | {"min_run_steps": 3}, {"heat_needed_kwh": 9.0}),
    "on-off-building": ("space_heating_hp", _ON_OFF | {"min_run_steps": 2} | _MODELLED, _INDOOR),
    # The room loses about 3 kW, and the lowest stage gives 8 kW of heat.
    "staged-building": ("space_heating_hp", _STAGED | {"min_run_steps": 2} | _MODELLED, _INDOOR),
    "combi": (
        "combi_heat_pump",
        _REAL_TANK | {"cop_dhw": 2.5, "cop_sh": 4.0, "min_run_steps": 2},
        {"current_temp_c": 51.0, "heat_needed_kwh": 5.0},
    ),
    "combi-building": (
        "combi_heat_pump",
        _REAL_TANK | {"cop_dhw": 2.5, "cop_sh": 4.0, "min_run_steps": 2} | _MODELLED,
        {"current_temp_c": 51.0} | _INDOOR,
    ),
}


def _solved(kind: str, config: dict[str, Any], state: dict[str, Any], prices: list[float]) -> Case:
    exported = [p - 0.02 for p in prices]
    return solve(
        *_inputs(kind, len(prices), config, state, prices=prices, export_prices=exported)
    )


@pytest.mark.rule("CHP-02")
@pytest.mark.parametrize(("kind", "config", "state"), _SOLVED.values(), ids=_SOLVED)
def test_solved_thermal_schedules_are_valid(
    kind: str, config: dict[str, Any], state: dict[str, Any]
) -> None:
    case = _solved(kind, config, state, _PRICES)
    # A device that never runs, or always, would pass most rules without testing them.
    power = [-setpoint.kw for _, setpoint in case.setpoints("dev")]
    assert max(power) > 1.0 and min(power) < 0.1
    if kind == "combi_heat_pump":
        assert max(case.internal("dev", "hot_water_kw")) > 1.0
        assert max(case.internal("dev", "space_heating_kw")) > 1.0
    assert_valid(case)
    assert_valid(idle_version(case))


def _on(case: Case) -> list[int]:
    """Return the steps in which the device runs."""
    return [t for t, setpoint in case.setpoints("dev") if setpoint.kw < -0.1]


# Each device could do with one step of heat, and has a minimum run of four steps.
_ONE_STEP: dict[str, tuple[str, dict[str, Any], dict[str, Any]]] = {
    "boiler": ("thermal_boiler", _REAL_TANK, {"current_temp_c": 58.0}),
    "on-off": ("space_heating_hp", _ON_OFF, {"heat_needed_kwh": 1.0}),
    "staged": ("space_heating_hp", _STAGED, {"heat_needed_kwh": 1.0}),
    "combi": (
        "combi_heat_pump",
        _REAL_TANK | {"cop_dhw": 1.0, "cop_sh": 4.0},
        {"current_temp_c": 58.0, "heat_needed_kwh": 1.0},
    ),
}


@pytest.mark.parametrize(("kind", "config", "state"), _ONE_STEP.values(), ids=_ONE_STEP)
def test_a_solved_run_may_be_cut_short_by_the_end_of_the_horizon(
    kind: str, config: dict[str, Any], state: dict[str, Any]
) -> None:
    """Only the last step is cheap. What a tank holds then has a value."""
    case = _solved(kind, config | {"min_run_steps": 4}, state, [0.50] * 7 + [0.01])
    assert _on(case) == [7]
    assert_valid(case)


@pytest.mark.rule("CHP-03")
@pytest.mark.parametrize(("kind", "config", "state"), _ONE_STEP.values(), ids=_ONE_STEP)
def test_a_solved_run_from_step_0_honours_its_minimum(
    kind: str, config: dict[str, Any], state: dict[str, Any]
) -> None:
    """Step 0 earns more than the three steps after it cost."""
    if "current_temp_c" in state:
        state = state | {"current_temp_c": 52.0}  # leaves room for four steps of heat
    case = _solved(kind, config | {"min_run_steps": 4}, state, [-0.90] + [0.10] * 7)
    assert _on(case)[:4] == [0, 1, 2, 3]
    assert_valid(case)


# One minimum run heats this tank by about 21 C, and its range is 15 C.
_SMALL_TANK = {
    "volume_liters": 200.0,
    "elec_power_kw": 2.0,
    "setpoint_c": 60.0,
    "min_temp_c": 45.0,
    "cooling_rate_k_per_hour": 1.0,
    "min_run_steps": 4,
}


@pytest.mark.rule("CHP-03")
@pytest.mark.parametrize("needed", [0.0, 1.0, 10.0])
def test_a_combi_has_a_schedule_when_a_minimum_run_does_not_fit_in_the_tank(needed: float) -> None:
    config = _SMALL_TANK | {"cop_dhw": 2.5, "cop_sh": 4.0}
    state = {"current_temp_c": 50.0, "heat_needed_kwh": needed}
    case = _solved("combi_heat_pump", config, state, _PRICES * 2)
    assert max(case.internal("dev", "hot_water_kw")) > 1.0
    assert_valid(case)


def test_a_boiler_has_a_schedule_when_a_minimum_run_does_not_fit_in_the_tank() -> None:
    config = _SMALL_TANK | {"cop": 2.5}
    case = _solved("thermal_boiler", config, {"current_temp_c": 50.0}, _PRICES * 2)
    assert _on(case)
    assert_valid(case)


def test_a_combi_has_a_schedule_when_neither_the_tank_nor_the_room_can_take_a_minimum_run() -> None:
    config = _SMALL_TANK | {"cop_dhw": 2.5, "cop_sh": 4.0} | _MODELLED
    # It is 21 C outside, so the room does not cool, and a step of heat adds 0.25 C.
    state = {
        "current_temp_c": 50.0,
        "heat_needed_kwh": 0.0,
        "current_indoor_temp_c": 20.8,
        "outdoor_temp_forecast_c": [21.0] * 24,
    }
    case = _solved("combi_heat_pump", config, state, _PRICES * 2)
    assert max(case.internal("dev", "hot_water_kw")) > 1.0
    assert_valid(case)


@pytest.mark.parametrize(
    ("kind", "config", "state"),
    [
        (
            "thermal_boiler",
            {"elec_power_kw": 3.0, "cooling_rate_k_per_hour": 1.5},
            {"current_temp_c": 52.0},
        ),
        (
            "combi_heat_pump",
            {"elec_power_kw": 4.0, "cop_dhw": 2.8, "cop_sh": 3.5},
            {"current_temp_c": 52.0, "heat_needed_kwh": 480.0},
        ),
    ],
    ids=["boiler", "combi"],
)
def test_a_tank_has_a_schedule_for_72_hours(
    kind: str, config: dict[str, Any], state: dict[str, Any]
) -> None:
    """Prices that differ in every step leave the solver many equally good moments to heat."""
    draw = random.Random(1)
    prices = [round(0.25 + draw.uniform(-0.12, 0.12), 4) for _ in range(288)]
    household_config, inputs = _inputs(
        kind, 288, _SMALL_TANK | {"min_run_steps": 2} | config, state, prices=prices
    )
    household_config.solver.time_limit_seconds = 10.0
    case = solve(household_config, inputs)
    assert case.result.solve_status == "optimal"
    assert_valid(case)


def test_reading_unpublished_values_does_not_change_the_result() -> None:
    kind, config, state = _SOLVED["combi"]
    case = _solved(kind, config, state, _PRICES)
    assert build_and_solve(case.bundle, case.config) == case.result


# The house can take all the heat, so only the heat pump's own limits count.
_ROOMY = {"building_thermal": _BIG_HOUSE | {"comfort_min_c": 5.0, "comfort_max_c": 40.0}}


def test_a_staged_heat_pump_stays_within_its_top_stage() -> None:
    config = _STAGED | _ROOMY
    case = _solved("space_heating_hp", config, _INDOOR, [-0.30] * 8)
    assert_valid(case)


def test_a_staged_heat_pump_honours_its_minimum_run() -> None:
    # With a single stage above zero, only the minimum run is tested.
    stages = [_STAGES[0], _STAGES[2]]
    config = {"stages": stages, "min_run_steps": 4} | _ROOMY
    prices = [0.30, -0.10, 0.30, 0.30, -0.10, 0.30, 0.30, 0.30]
    case = _solved("space_heating_hp", config, _INDOOR, prices)
    assert_valid(case)


@pytest.mark.rule("SH-04")
def test_a_staged_heat_pump_stays_off_without_heat_demand() -> None:
    case = _solved("space_heating_hp", _STAGED, {"heat_needed_kwh": 0.0}, [-0.30] * 8)
    assert_valid(case)


@pytest.mark.rule("SH-04")
def test_an_on_off_heat_pump_stays_off_without_heat_demand() -> None:
    case = _solved("space_heating_hp", _ON_OFF, {"heat_needed_kwh": 0.0}, [-0.30] * 8)
    assert_valid(case)


@pytest.mark.rule("CHP-02")
def test_a_combi_does_not_heat_the_house_without_heat_demand() -> None:
    config = _REAL_TANK | {"cop_dhw": 2.5, "cop_sh": 4.0, "min_run_steps": 0}
    state = {"current_temp_c": 52.0, "heat_needed_kwh": 0.0}
    case = _solved("combi_heat_pump", config, state, [-0.30] * 8)
    # The tank would get too cold without heat, so the unit does run.
    assert max(case.internal("dev", "hot_water_kw")) > 1.0
    assert max(case.internal("dev", "space_heating_kw")) < 0.1
    assert_valid(case)
