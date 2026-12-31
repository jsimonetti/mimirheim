"""Tests for the GRID, BAL and POST rules of the validator.

Every rule is shown to fail on a schedule that breaks only that rule. The
schedules are written by hand, so these tests do not depend on the solver.
"""

from datetime import timedelta

import pytest

from mimirheim.config.schema import MimirheimConfig
from mimirheim.core.bundle import BatteryInputs, SolveResult
from tests.validator import Case, assert_valid
from tests.validator.rules.balance import DEVICE_SECTIONS
from tests.validator_support import T0, assert_breaks, bundle, check, household, idle_version, schedule, solve

_HOUSE = {"static_loads": {"house": {}}, "pv_arrays": {"roof": {"max_power_kw": 8.0}}}


def _case(
    grid_kw: list[float], load_kw: list[float], *, suppressed: bool = False, **config: object
) -> Case:
    """A household with the given grid power and load. Negative load is PV surplus."""
    load = [max(0.0, kw) for kw in load_kw]
    pv = [max(0.0, -kw) for kw in load_kw]
    return Case(
        config=household(**(_HOUSE | config)),
        bundle=bundle(len(grid_kw), load=load, pv=pv),
        result=schedule(
            grid_kw,
            {"house": ("static_load", [-kw for kw in load], None), "roof": ("pv", pv, None)},
            dispatch_suppressed=suppressed,
        ),
    )


_LOSSLESS = {
    "capacity_kwh": 10.0,
    "charge_segments": [{"power_max_kw": 4.0, "efficiency": 1.0}],
    "discharge_segments": [{"power_max_kw": 4.0, "efficiency": 1.0}],
}


def _with_battery(
    grid_kw: list[float], load_kw: list[float], *, soc: float = 5.0, **config: object
) -> Case:
    """The house of ``_case`` with a battery that makes up for the difference."""
    house = _case(grid_kw, load_kw, **config)
    power = [load - grid for grid, load in zip(grid_kw, load_kw, strict=True)]
    charge = [soc - sum(power[: t + 1]) / 4 for t in range(len(power))]
    devices = {
        name: (kind, [step.devices[name].kw for step in house.result.schedule], None)
        for name, kind in (("house", "static_load"), ("roof", "pv"))
    }
    return Case(
        config=household(**(_HOUSE | {"batteries": {"bat": _LOSSLESS}} | config)),
        bundle=house.bundle.model_copy(
            update={"battery_inputs": {"bat": BatteryInputs(soc_kwh=soc)}}
        ),
        result=schedule(grid_kw, devices | {"bat": ("battery", power, charge)}),
    )


def _replace_grid(case: Case, step: int, imported: float, exported: float) -> Case:
    steps = list(case.result.schedule)
    steps[step] = steps[step].model_copy(
        update={"grid_import_kw": imported, "grid_export_kw": exported}
    )
    result = case.result.model_copy(update={"schedule": steps})
    return Case(config=case.config, bundle=case.bundle, result=result)


def test_a_correct_schedule_has_no_violations() -> None:
    assert check(_case([1.0, 2.0], [1.0, 2.0])) == []


@pytest.mark.parametrize("flows", [(-1.0, -2.0), (0.5, -0.5)])
def test_grid_01_negative_flow(flows: tuple[float, float]) -> None:
    # Import minus export still equals the load, so the balance holds.
    load = flows[0] - flows[1]
    case = _replace_grid(_case([load, load], [load, load]), 1, *flows)
    assert_breaks(case, "GRID-01", step=1)


@pytest.mark.parametrize("sign", [1.0, -1.0])
def test_grid_02_connection_limit(sign: float) -> None:
    """The house itself stays at the limit, and a battery adds the rest."""
    grid = {"import_limit_kw": 3.0, "export_limit_kw": 3.0}
    assert check(_with_battery([sign * 3.0], [sign * 3.0], grid=grid)) == []
    above = _with_battery([0.0, sign * 3.1], [0.0, sign * 3.0], grid=grid)
    assert_breaks(above, "GRID-02", step=1)


def test_grid_03_import_and_export_in_one_step() -> None:
    assert_breaks(_replace_grid(_case([1.0, 1.0], [1.0, 1.0]), 1, 2.0, 1.0), "GRID-03", step=1)


@pytest.mark.parametrize(("cap", "sign"), [("max_import_kw", 1.0), ("max_export_kw", -1.0)])
def test_grid_04_configured_cap(cap: str, sign: float) -> None:
    at_cap = _with_battery([sign * 2.0], [sign * 2.0], constraints={cap: 2.0})
    assert check(at_cap) == []
    above = _with_battery([0.0, sign * 2.1], [0.0, sign * 2.0], constraints={cap: 2.0})
    assert_breaks(above, "GRID-04", step=1)


# --- An excess that only devices without a choice cause ------------------------

every_limit = pytest.mark.parametrize(
    ("config", "rule"),
    [
        ({"grid": {"import_limit_kw": 3.0, "export_limit_kw": 3.0}}, "GRID-02"),
        ({"constraints": {"max_import_kw": 3.0, "max_export_kw": 3.0}}, "GRID-04"),
    ],
    ids=["connection", "cap"],
)
both_directions = pytest.mark.parametrize("sign", [1.0, -1.0], ids=["import", "export"])


@every_limit
@both_directions
def test_an_excess_that_nothing_can_change_is_accepted(sign: float, config: dict, rule: str) -> None:
    assert check(_case([0.0, sign * 5.0], [0.0, sign * 5.0], **config)) == []


@every_limit
@both_directions
def test_a_battery_that_could_help_must_help(sign: float, config: dict, rule: str) -> None:
    """The battery is half full, so it can give and take."""
    idle = _with_battery([0.0, sign * 5.0], [0.0, sign * 5.0], **config)
    assert_breaks(idle, rule, step=1)
    helping = _with_battery([0.0, sign * 3.0], [0.0, sign * 5.0], **config)
    assert check(helping) == []


@every_limit
@both_directions
def test_a_battery_without_room_need_not_help(sign: float, config: dict, rule: str) -> None:
    """An empty one has nothing to give, and a full one takes nothing."""
    soc = 0.0 if sign > 0 else 10.0
    assert check(_with_battery([sign * 5.0], [sign * 5.0], soc=soc, **config)) == []


@every_limit
@both_directions
def test_a_battery_that_needs_its_room_later_need_not_help(
    sign: float, config: dict, rule: str
) -> None:
    """All that it can do goes to step 1, which is just as far above the limit."""
    soc = 0.5 if sign > 0 else 9.5
    case = _with_battery([sign * 5.0, sign * 3.0], [sign * 5.0, sign * 5.0], soc=soc, **config)
    assert check(case) == []


@every_limit
@both_directions
def test_nothing_may_add_to_an_excess(sign: float, config: dict, rule: str) -> None:
    case = _with_battery([sign * 5.5], [sign * 5.0], **config)
    assert_breaks(case, rule, step=0)


def test_a_device_that_could_be_off_must_be_off() -> None:
    """The battery hides the car: import is still below what the load needs."""
    grid = {"import_limit_kw": 3.0, "export_limit_kw": 3.0}
    car = {"capacity_kwh": 40.0, "charge_segments": [{"power_max_kw": 4.0, "efficiency": 1.0}]}
    config = household(**_HOUSE, grid=grid, batteries={"bat": _LOSSLESS}, ev_chargers={"car": car})
    inputs = bundle(
        1,
        load=5.0,
        battery_inputs={"bat": {"soc_kwh": 1.0}},
        ev_inputs={"car": {"available": True, "soc_kwh": 5.0}},
    )

    def case(car_kw: float) -> Case:
        # The battery gives all it has: 4 kW is 1 kWh. The excess is what the car draws less 2 kW.
        result = schedule(
            [5.0 + car_kw - 4.0],
            {
                "house": ("static_load", [-5.0], None),
                "roof": ("pv", [0.0], None),
                "bat": ("battery", [4.0], [0.0]),
                "car": ("ev_charger", [-car_kw], [5.0 + car_kw / 4]),
            },
        )
        return Case(config=config, bundle=inputs, result=result)

    assert check(case(2.0)) == []
    assert_breaks(case(3.0), "GRID-02", step=0)


@pytest.mark.parametrize("export_kw", [0.0, 5.0])
def test_an_appliance_with_a_run_that_the_panels_need_may_stay(export_kw: float) -> None:
    """In step 1 the panels with a switch deliver 1 kW more than the load takes.

    Without the appliance that must be exported. If that is not allowed, the panels must
    be off, and then step 1 imports 4 kW. So its run may also pass through step 0.
    """
    config = household(
        static_loads={"house": {}},
        pv_arrays={"roof": {"max_power_kw": 8.0, "capabilities": {"on_off": True}}},
        deferrable_loads={"washer": {"power_profile": [1.0, 1.0]}},
        batteries={"bat": _LOSSLESS},
        grid={"import_limit_kw": 3.0, "export_limit_kw": export_kw},
    )
    window = {"earliest": T0, "latest": T0 + timedelta(minutes=30)}
    inputs = bundle(
        2,
        load=[7.0, 4.0],
        pv=[0.0, 5.0],
        battery_inputs={"bat": {"soc_kwh": 0.5}},
        deferrable_windows={"washer": window},
    )
    result = schedule(
        [6.0, 0.0],
        {
            "house": ("static_load", [-7.0, -4.0], None),
            "roof": ("pv", [0.0, 5.0], None),
            "washer": ("deferrable_load", [-1.0, -1.0], None),
            "bat": ("battery", [2.0, 0.0], [0.0, 0.0]),
        },
        deferrable_recommended_starts={"washer": T0},
    )
    for step in result.schedule:
        step.devices["roof"].on_off_active = step.devices["roof"].kw > 0.0
    case = Case(config=config, bundle=inputs, result=result)
    if export_kw:
        assert_breaks(case, "GRID-02", step=0)
    else:
        assert check(case) == []


def test_panels_that_could_be_off_must_be_off() -> None:
    grid = {"import_limit_kw": 3.0, "export_limit_kw": 3.0}
    panels = {
        "roof": {"max_power_kw": 8.0},
        "shed": {"max_power_kw": 8.0, "capabilities": {"on_off": True}},
    }
    config = household(static_loads={"house": {}}, pv_arrays=panels, grid=grid)
    inputs = bundle(1, load=1.0, pv=6.0, pv_forecasts={"roof": [5.0], "shed": [1.0]})

    def case(shed_kw: float) -> Case:
        result = schedule(
            [-4.0 - shed_kw],
            {
                "house": ("static_load", [-1.0], None),
                "roof": ("pv", [5.0], None),
                "shed": ("pv", [shed_kw], None),
            },
        )
        result.schedule[0].devices["shed"].on_off_active = shed_kw > 0.0
        return Case(config=config, bundle=inputs, result=result)

    assert check(case(0.0)) == []
    assert_breaks(case(1.0), "GRID-02", step=0)




def test_bal_01_power_does_not_balance() -> None:
    assert_breaks(_case([1.0, 1.5], [1.0, 1.0]), "BAL-01", step=1)


def test_bal_02_a_configured_device_is_left_out() -> None:
    config = household(**_HOUSE, thermal_boilers={"tank": _BOILER})
    inputs = bundle(1, load=1.0, thermal_boiler_inputs={"tank": {"current_temp_c": 50.0}})
    case = Case(config=config, bundle=inputs, result=_case([1.0], [1.0]).result)
    assert_breaks(case, "BAL-02", step=0, device="tank")


def test_bal_02_a_device_is_missing_from_one_step() -> None:
    case = _case([0.0, 0.0], [0.0, 0.0])
    del case.result.schedule[1].devices["house"]
    assert_breaks(case, "BAL-02", step=1, device="house")


def test_bal_02_a_device_that_is_not_configured() -> None:
    case = _case([0.0], [0.0])
    case.result.schedule[0].devices["ghost"] = case.result.schedule[0].devices["house"]
    assert_breaks(case, "BAL-02", step=0, device="ghost")


def test_bal_02_a_device_with_the_type_of_another() -> None:
    case = _case([0.0], [0.0])
    case.result.schedule[0].devices["house"].type = "pv"
    assert_breaks(case, "BAL-02", step=0, device="house")


def test_bal_02_a_schedule_that_stops_early_or_skips_a_step() -> None:
    short = _case([1.0, 1.0], [1.0, 1.0])
    short.result.schedule.pop()
    assert_breaks(short, "BAL-02", step=None)
    misnumbered = _case([1.0, 1.0], [1.0, 1.0])
    misnumbered.result.schedule[1].t = 2
    assert_breaks(misnumbered, "BAL-02", step=None)


def test_bal_02_knows_every_device_section_of_the_configuration() -> None:
    """A new device type must be added to the rule, or it would go unchecked."""
    sections = {
        name
        for name, field in MimirheimConfig.model_fields.items()
        if str(field.annotation).startswith("dict[")
    }
    assert set(DEVICE_SECTIONS) == sections


@pytest.mark.parametrize(
    ("kw", "config"),
    [
        (3.1, {"grid": {"import_limit_kw": 3.0, "export_limit_kw": 3.0}}),
        (-3.1, {"grid": {"import_limit_kw": 3.0, "export_limit_kw": 3.0}}),
        (3.1, {"constraints": {"max_import_kw": 3.0}}),
        (-3.1, {"constraints": {"max_export_kw": 3.0}}),
    ],
)
def test_post_01_idle_schedule_breaks_a_grid_rule(kw: float, config: dict) -> None:
    assert check(_case([3.0], [3.0], suppressed=True, **config)) == []
    assert_breaks(_case([0.0, kw], [0.0, kw], suppressed=True, **config), "POST-01", step=1)


_BOILER = {
    "volume_liters": 200.0,
    "elec_power_kw": 2.0,
    "setpoint_c": 60.0,
    "min_temp_c": 40.0,
    "cooling_rate_k_per_hour": 0.5,
}


def _surplus_household() -> tuple[MimirheimConfig, object]:
    """3 kW of PV, 0.2 kW of load and a 1 kW export limit; a battery takes the rest."""
    segments = [{"power_max_kw": 5.0, "efficiency": 0.95}]
    config = household(
        **_HOUSE,
        grid={"import_limit_kw": 10.0, "export_limit_kw": 1.0},
        batteries={
            "bat": {
                "capacity_kwh": 10.0,
                "charge_segments": segments,
                "discharge_segments": segments,
            }
        },
    )
    return config, bundle(4, load=0.2, pv=3.0, battery_inputs={"bat": {"soc_kwh": 2.0}})


def test_post_01_the_solved_surplus_household_is_valid() -> None:
    assert_valid(solve(*_surplus_household()))


def test_post_01_the_idle_surplus_household_is_valid() -> None:
    """Idling the battery would export 2.8 kW, so the solved schedule is published."""
    published = idle_version(solve(*_surplus_household()))
    assert not published.result.dispatch_suppressed
    assert_valid(published)


def test_an_infeasible_result_is_not_valid() -> None:
    case = _case([1.0], [1.0])
    result = SolveResult(strategy="minimize_cost", objective_value=0, solve_status="infeasible", schedule=[])
    assert_breaks(Case(config=case.config, bundle=case.bundle, result=result), "BAL-02", step=None)
