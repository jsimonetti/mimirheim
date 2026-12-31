"""Tests for rules of ``mimirheim/docs/specs/space-heating.md`` that no other test singles out.

Each test names its rule with a marker. The other rules have their marker on
tests elsewhere. The household goes through ``build_and_solve``, and only what
it publishes is checked, so these tests do not depend on how the rules are
written in the solver model.

The numbers can be followed by hand:

- The heat pump gives 8 kW of heat at 2 kW, so 2 kWh in a step. With stages it
  also gives 15 kW at 5 kW.
- The house holds 2 kWh per degree. Each step it loses a tenth of the
  difference with outside, where it is 10 C.
"""

from typing import Any

import pytest
from pydantic import ValidationError

from mimirheim.config.schema import SpaceHeatingConfig
from tests.validator import Case, assert_valid
from tests.validator_support import bundle, household, idle_version, solve

_STAGES = [
    {"elec_kw": 0.0, "cop": 0.0},
    {"elec_kw": 2.0, "cop": 4.0},
    {"elec_kw": 5.0, "cop": 3.0},
]
_ON_OFF = {"elec_power_kw": 2.0, "cop": 4.0, "min_run_steps": 0}
_STAGED = {"stages": _STAGES, "min_run_steps": 0}
_HOUSE = {
    "building_thermal": {
        "thermal_capacity_kwh_per_k": 2.0,
        "heat_loss_coeff_kw_per_k": 0.8,
        "comfort_min_c": 19.0,
        "comfort_max_c": 21.0,
    }
}

# A step heats the tank by 1 C, of which it loses 0.5 C, or gives the house 4 kWh.
_COMBI = {
    "elec_power_kw": 4.0,
    "cop_dhw": 1.0,
    "cop_sh": 4.0,
    "min_run_steps": 0,
    "volume_liters": 3600 / 4.186,
    "setpoint_c": 60.0,
    "min_temp_c": 50.0,
    "cooling_rate_k_per_hour": 2.0,
}

both_modes = pytest.mark.parametrize("config", [_ON_OFF, _STAGED], ids=["on-off", "staged"])


def _solve(
    config: dict[str, Any],
    prices: list[float],
    needed: float = 0.0,
    grid: dict[str, float] | None = None,
    **state: Any,
) -> Case:
    """Solve a house with only a heat pump, which is called ``hp``.

    With ``cop_dhw`` in its configuration it is a combined heat pump.
    """
    if "building_thermal" in config:
        weather = {"outdoor_temp_forecast_c": [10.0] * len(prices)}
        state = weather | {"current_indoor_temp_c": 20.0} | state
    section, inputs = "space_heating_hps", "space_heating_inputs"
    if "cop_dhw" in config:
        section, inputs = "combi_heat_pumps", "combi_hp_inputs"
    grid = grid or {"import_limit_kw": 10.0, "export_limit_kw": 10.0}
    return solve(
        household(**{section: {"hp": config}}, grid=grid, solver={"threads": 1}),
        bundle(
            len(prices),
            prices=prices,
            export_prices=[price - 0.02 for price in prices],
            **{inputs: {"hp": {"heat_needed_kwh": needed} | state}},
        ),
    )


def _drawn(case: Case) -> list[float]:
    """Return the power that the heat pump draws in each step, rounded."""
    return [round(-setpoint.kw, 3) + 0.0 for _, setpoint in case.setpoints("hp")]


@pytest.mark.rule("SH-01")
@both_modes
def test_the_heat_demand_is_met_at_the_cheapest_moment(config: dict[str, Any]) -> None:
    # 4 kWh takes two steps at 2 kW, where a kWh of heat costs least.
    drawn = _drawn(_solve(config, [0.50, 0.10, 0.50, 0.11], needed=4.0))
    assert drawn == [0.0, 2.0, 0.0, 2.0]


@pytest.mark.rule("SH-02")
@both_modes
@pytest.mark.parametrize("building", [{}, _HOUSE], ids=["demand", "building"])
def test_a_little_heat_takes_the_lowest_power_that_there_is(
    config: dict[str, Any], building: dict[str, Any]
) -> None:
    # The demand is 0.1 kWh. The room would get 0.01 C too cold.
    state = {"current_indoor_temp_c": 19.99} if building else {}
    drawn = _drawn(_solve(config | building, [0.10], needed=0.1, **state))
    assert drawn == [2.0]


@pytest.mark.rule("SH-02")
def test_a_heat_pump_does_not_exceed_its_top_stage() -> None:
    wide = {"building_thermal": _HOUSE["building_thermal"] | {"comfort_max_c": 40.0}}
    assert _drawn(_solve(_STAGED, [-0.30] * 4, needed=0.1)) == [5.0] * 4
    assert _drawn(_solve(_STAGED | wide, [-0.30] * 4)) == [5.0] * 4


@pytest.mark.rule("SH-03")
@both_modes
@pytest.mark.parametrize(
    ("prices", "expected"),
    [
        # One step of heat is enough, and step 2 or step 0 pays for the steps after it.
        ([0.50, 0.50, -0.90, 0.10, 0.10, 0.10, 0.10, 0.10], [0, 0, 1, 1, 1, 0, 0, 0]),
        ([-0.90, 0.10, 0.10, 0.10, 0.10, 0.10, 0.10, 0.10], [1, 1, 1, 0, 0, 0, 0, 0]),
        ([0.50, 0.50, 0.50, 0.50, 0.50, 0.50, 0.50, 0.01], [0, 0, 0, 0, 0, 0, 0, 1]),
    ],
    ids=["middle", "step-0", "end"],
)
def test_a_run_lasts_for_the_minimum_or_until_the_end_of_the_horizon(
    config: dict[str, Any], prices: list[float], expected: list[int]
) -> None:
    case = _solve(config | {"min_run_steps": 3}, prices, needed=1.0)
    assert [int(kw > 0.0) for kw in _drawn(case)] == expected


@pytest.mark.rule("SH-07")
def test_between_two_stages_the_heat_is_on_the_line_between_them() -> None:
    # Halfway 2 and 5 kW it gives (8 + 15) / 2 = 11.5 kW, so 2.875 kWh in a step.
    assert _drawn(_solve(_STAGED, [0.30], needed=2.875)) == [3.5]


@pytest.mark.rule("SH-07")
def test_the_line_does_not_skip_a_stage() -> None:
    # Halfway 3 and 5 kW it gives (9 + 20) / 2 = 14.5 kW, so 3.625 kWh in a step. On
    # a line from 2 to 5 kW it would need less than 3.7 kW for that.
    stages = [(0.0, 0.0), (2.0, 4.0), (3.0, 3.0), (5.0, 4.0)]
    config = {"stages": [{"elec_kw": kw, "cop": cop} for kw, cop in stages], "min_run_steps": 0}
    assert _drawn(_solve(config, [0.30], needed=3.625)) == [4.0]


@pytest.mark.rule("SH-08")
@both_modes
@pytest.mark.parametrize(("wear", "runs"), [(0.04, True), (0.06, False)])
def test_wear_costs_its_rate_for_each_kwh(config: dict[str, Any], wear: float, runs: bool) -> None:
    # A demand is met in step 0. In the other steps 1 kWh earns 0.05 EUR.
    case = _solve(config | {"wear_cost_eur_per_kwh": wear}, [-0.90, -0.05, -0.05], needed=1.0)
    assert [kw > 0.0 for kw in _drawn(case)] == [True, runs, runs]


@pytest.mark.rule("SH-09")
@pytest.mark.parametrize(
    ("config", "naive"),
    [
        (_ON_OFF, 0.35),  # 1 kWh at 2 kW: 0.5 x 0.40 + 0.5 x 0.30
        (_STAGED, 0.40),  # 1 kWh at 5 kW fits in the first step
    ],
    ids=["on-off", "staged"],
)
def test_the_naive_cost_heats_from_the_first_step(config: dict[str, Any], naive: float) -> None:
    case = _solve(config, [0.40, 0.30, 0.10, 0.10], needed=4.0)
    assert _drawn(case) == [0.0, 0.0, 2.0, 2.0]
    assert case.result.naive_cost_eur == pytest.approx(naive)


@pytest.mark.rule("SH-10")
@pytest.mark.parametrize(
    "config",
    [
        {},
        {"elec_power_kw": 2.0},
        {"cop": 4.0},
        {"elec_power_kw": 2.0, "cop": 4.0, "stages": _STAGES},
        {"cop": 4.0, "stages": _STAGES},
    ],
)
def test_the_configuration_has_one_way_to_give_the_power(config: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        SpaceHeatingConfig.model_validate(config)


@pytest.mark.rule("SH-11")
@pytest.mark.parametrize(
    "powers",
    [
        [1.0, 2.0],
        [0.0, 2.0, 2.0],
        [0.0, 5.0, 2.0],
    ],
)
def test_stages_start_at_zero_and_go_up(powers: list[float]) -> None:
    stages = [{"elec_kw": kw, "cop": 3.0 if kw else 0.0} for kw in powers]
    with pytest.raises(ValidationError):
        SpaceHeatingConfig.model_validate({"stages": stages})


@pytest.mark.rule("SH-12")
@both_modes
def test_a_small_demand_does_not_limit_the_heat(config: dict[str, Any]) -> None:
    drawn = _drawn(_solve(config, [-0.30] * 4, needed=0.1))
    assert min(drawn) > 0.0


@pytest.mark.rule("SH-13")
@both_modes
def test_a_demand_that_the_connection_cannot_carry_does_not_cost_the_schedule(
    config: dict[str, Any],
) -> None:
    grid = {"import_limit_kw": 1.0, "export_limit_kw": 1.0}
    case = _solve(config, [0.30] * 4, needed=2.0, grid=grid)
    assert _drawn(case) == [0.0] * 4
    assert_valid(case)


@pytest.mark.rule("SH-14")
@both_modes
def test_a_small_saving_does_not_stop_the_heat_pump(config: dict[str, Any]) -> None:
    segments = [{"power_max_kw": 1.0, "efficiency": 1.0}]
    battery = {
        "capacity_kwh": 5.0,
        "charge_segments": segments,
        "discharge_segments": segments,
    }
    case = solve(
        household(space_heating_hps={"hp": config}, batteries={"bat": battery}),
        bundle(
            3,
            prices=[0.50, 0.10, 0.50],
            space_heating_inputs={"hp": {"heat_needed_kwh": 2.0}},
            battery_inputs={"bat": {"soc_kwh": 2.0}},
        ),
    )
    idle = idle_version(case)
    assert idle.result.dispatch_suppressed
    assert any(step.devices["bat"].kw for step in case.result.schedule)
    assert not any(step.devices["bat"].kw for step in idle.result.schedule)
    assert _drawn(idle) == _drawn(case) == [0.0, 2.0, 0.0]


@pytest.mark.rule("BTM-01")
def test_a_combined_heat_pump_does_not_overheat_the_room() -> None:
    # Running pays, so only the band limits the heat for the house. The tank is full.
    case = _solve(_COMBI | _HOUSE, [-0.30] * 8, current_temp_c=59.9)
    assert max(case.internal("hp", "space_heating_kw")) > 0.0
    assert_valid(case)


@pytest.mark.rule("BTM-02")
@both_modes
def test_a_room_that_is_back_in_its_band_stays_there(config: dict[str, Any]) -> None:
    # Heating is expensive once the room is back, and earns money after that.
    prices = [0.90] * 6 + [-0.90] * 6
    case = _solve(config | _HOUSE, prices, current_indoor_temp_c=18.5)
    assert_valid(case)


@pytest.mark.rule("BTM-03")
@pytest.mark.parametrize(
    ("outdoor", "expected"),
    [
        ([20.0, 10.0, 20.0], [0.0, 0.0, 0.0]),  # 20.0, 19.0 and 19.1 C
        ([20.0, 10.0, 18.0], [0.0, 0.0, 2.0]),  # 20.0, 19.0 and 18.9 C
    ],
)
def test_the_room_follows_the_outdoor_forecast_of_each_step(
    outdoor: list[float], expected: list[float]
) -> None:
    case = _solve(_ON_OFF | _HOUSE, [0.50, 0.50, 0.10], outdoor_temp_forecast_c=outdoor)
    assert _drawn(case) == expected


@pytest.mark.rule("BTM-04")
@both_modes
@pytest.mark.parametrize("needed", [0.0, 500.0])
def test_a_building_model_ignores_the_heat_demand(config: dict[str, Any], needed: float) -> None:
    # The room cools from 21.0 to 19.9 and 18.91 C, so it needs one step of heat.
    prices = [0.50, 0.10]
    drawn = _drawn(_solve(config | _HOUSE, prices, needed=needed, current_indoor_temp_c=21.0))
    assert drawn == [0.0, 2.0]


@pytest.mark.rule("BTM-06")
@both_modes
def test_heat_left_in_the_room_has_no_value(config: dict[str, Any]) -> None:
    # The room ends at 19.8 C without heat. The last step is cheap, but not free.
    mild = {"current_indoor_temp_c": 20.9, "outdoor_temp_forecast_c": [15.0, 15.0]}
    assert _drawn(_solve(config | _HOUSE, [0.90, 0.01], **mild)) == [0.0, 0.0]


@pytest.mark.rule("BTM-08")
@both_modes
def test_a_room_that_cannot_be_kept_warm_gets_all_the_heat(config: dict[str, Any]) -> None:
    # At -90 C outside the room loses 11 C in a step.
    case = _solve(config | _HOUSE, [0.30] * 2, outdoor_temp_forecast_c=[-90.0] * 2)
    assert _drawn(case) == [2.0 if config is _ON_OFF else 5.0] * 2
    assert_valid(case)


@pytest.mark.rule("BTM-10")
@pytest.mark.parametrize(
    "missing",
    [
        {"current_indoor_temp_c": None},
        {"outdoor_temp_forecast_c": None},
        {"outdoor_temp_forecast_c": [10.0]},
    ],
    ids=["no-indoor", "no-outdoor", "short-outdoor"],
)
def test_a_building_model_without_its_temperatures_is_refused(missing: dict[str, Any]) -> None:
    with pytest.raises(ValueError, match="'hp'"):
        _solve(_ON_OFF | _HOUSE, [0.30] * 2, **missing)


@pytest.mark.rule("BTM-09")
@pytest.mark.parametrize(
    ("tank", "room", "outdoor", "water"),
    [
        # Four steps bring the tank to 50.2 C, and a fifth keeps it above 50 C.
        # The room needs only one step, but has to wait for that.
        (48.2, 18.9, 10.0, [4, 4, 4, 4, 4, 0]),
        # Six steps make it 50.5 C. After that it can do without heat every other step.
        # The room is cold until the end, and gets those steps.
        (47.5, 8.0, 0.0, [4, 4, 4, 4, 4, 4, 0, 4, 0, 4, 0, 4]),
    ],
)
def test_hot_water_comes_before_a_cold_room(
    tank: float, room: float, outdoor: float, water: list[int]
) -> None:
    steps = len(water)
    state = {"current_temp_c": tank, "current_indoor_temp_c": room}
    weather = {"outdoor_temp_forecast_c": [outdoor] * steps}
    case = _solve(_COMBI | _HOUSE, [0.30] * steps, **state, **weather)
    assert [round(kw) for kw in case.internal("hp", "hot_water_kw")] == water
    house = [round(kw) for kw in case.internal("hp", "space_heating_kw")]
    assert house == [4 - kw for kw in water]
