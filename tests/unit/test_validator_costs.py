"""Tests for the ACC rules of the validator: the reported costs.

The household below has every device type, and its costs are worked out by hand
per device. That shows two things: the validator arrives at the same totals, and
a report that leaves out one device type is rejected.

Four steps of a quarter hour. Import costs 0.40, 0.40, 0.20 and 0.20 EUR/kWh,
0.30 on average. The house imports in every step, in the plan and in the
baseline, so the total is the sum of what each device adds.
"""

import math
from datetime import timedelta
from typing import Any

import pytest

from tests.validator import Case, assert_valid
from tests.validator.rules.balance import DEVICE_SECTIONS
from tests.validator.rules.costs import Costs, grid_cost_eur, idle_schedule, recomputed_costs
from tests.validator_support import (
    T0,
    assert_costs_break,
    bundle,
    cost_violations,
    household,
    idle_version,
    schedule,
    solve,
)

_PRICES = [0.40, 0.40, 0.20, 0.20]


def _segments(efficiency: float, power_kw: float = 4.0) -> list[dict[str, float]]:
    return [{"power_max_kw": power_kw, "efficiency": efficiency}]


_CURVE = [{"power_kw": p, "efficiency": e} for p, e in ((0.0, 0.80), (1.0, 0.90), (5.0, 0.95))]


def _steps(count: float) -> timedelta:
    return timedelta(minutes=15) * count


_CONFIG: dict[str, Any] = {
    "grid": {"import_limit_kw": 25.0, "export_limit_kw": 25.0},
    "static_loads": {"house": {}},
    "pv_arrays": {"roof": {"max_power_kw": 2.0}},
    "batteries": {
        "bat": {
            "capacity_kwh": 10.0,
            "charge_segments": _segments(1.0),
            "discharge_segments": _segments(0.9),
        }
    },
    "ev_chargers": {
        "car": {"capacity_kwh": 50.0, "charge_segments": _segments(1.0)},
        "van": {
            "capacity_kwh": 50.0,
            "charge_segments": _segments(1.0),
            "discharge_segments": _segments(0.8),
        },
    },
    "hybrid_inverters": {
        "hybrid": {
            "capacity_kwh": 10.0,
            "max_charge_kw": 4.0,
            "max_discharge_kw": 4.0,
            "battery_charge_efficiency": 1.0,
            "battery_discharge_efficiency": 0.8,
            "inverter_efficiency": 0.9,
            "max_pv_kw": 2.0,
        }
    },
    "deferrable_loads": {"washer": {"power_profile": [2.0]}},
    "thermal_boilers": {
        "boiler": {
            "volume_liters": 100.0,
            "elec_power_kw": 2.0,
            "setpoint_c": 60.0,
            "cooling_rate_k_per_hour": 0.0,
            "min_run_steps": 1,
        }
    },
    "space_heating_hps": {"heating": {"elec_power_kw": 2.0, "cop": 3.0, "min_run_steps": 1}},
    "combi_heat_pumps": {
        "combi": {
            "elec_power_kw": 2.0,
            "cop_dhw": 3.0,
            "cop_sh": 3.0,
            "volume_liters": 100.0,
            "setpoint_c": 60.0,
            "cooling_rate_k_per_hour": 0.0,
            "min_run_steps": 1,
        }
    },
}

_INPUTS: dict[str, Any] = {
    "prices": _PRICES,
    "load": 8.0,
    "pv": 2.0,
    "battery_inputs": {"bat": {"soc_kwh": 5.0}},
    "ev_inputs": {
        "car": {"soc_kwh": 5.0, "available": True},
        "van": {"soc_kwh": 5.0, "available": True},
    },
    "hybrid_inverter_inputs": {"hybrid": {"soc_kwh": 5.0, "pv_forecast_kw": [2.0] * 4}},
    "deferrable_windows": {"washer": {"earliest": T0, "latest": T0 + _steps(4)}},
    "thermal_boiler_inputs": {"boiler": {"current_temp_c": 50.0}},
    "space_heating_inputs": {"heating": {"heat_needed_kwh": 1.5}},
    "combi_hp_inputs": {"combi": {"current_temp_c": 50.0, "heat_needed_kwh": 1.5}},
}

# The schedule: type, power per step, state of charge per step.
_PLAN: dict[str, tuple[str, list[float], list[float] | None]] = {
    "house": ("static_load", [-8.0] * 4, None),
    "roof": ("pv", [2.0] * 4, None),
    "bat": ("battery", [0.0, 0.0, -4.0, 0.0], [5.0, 5.0, 6.0, 6.0]),
    "car": ("ev_charger", [0.0, 0.0, -4.0, 0.0], [5.0, 5.0, 6.0, 6.0]),
    "van": ("ev_charger", [0.0, 0.0, 0.0, -4.0], [5.0, 5.0, 5.0, 6.0]),
    # Its panels feed the house, and in step 2 its battery.
    "hybrid": ("hybrid_inverter", [1.8, 1.8, 0.0, 1.8], [5.0, 5.0, 5.5, 5.5]),
    "washer": ("deferrable_load", [0.0, 0.0, 0.0, -2.0], None),
    "boiler": ("thermal_boiler", [0.0, 0.0, -2.0, 0.0], None),
    "heating": ("space_heating_hp", [0.0, 0.0, -2.0, 0.0], None),
    "combi": ("combi_heat_pump", [0.0, 0.0, -2.0, 0.0], None),
}

# What each device adds to the three values, in EUR.
_SHARES: dict[str, Costs] = {
    # 2 kWh per step, at 1.20 EUR for one kWh in each step.
    "house": Costs(naive=2.40, optimised=2.40, credit=0.0),
    "roof": Costs(naive=-0.60, optimised=-0.60, credit=0.0),
    # Buys 1 kWh at 0.20, of which 0.9 kWh comes back, worth 0.30 each.
    "bat": Costs(naive=0.0, optimised=0.20, credit=0.27),
    # The baseline charges the same 1 kWh in step 0, at 0.40. Not storage.
    "car": Costs(naive=0.40, optimised=0.20, credit=0.0),
    # Can discharge, so it is storage and not part of the baseline.
    "van": Costs(naive=0.0, optimised=0.20, credit=0.24),
    # 0.45 kWh per step, but in step 2 the 0.5 kWh DC is stored: 0.30 * 0.5 * 0.8 * 0.9.
    "hybrid": Costs(naive=-0.54, optimised=-0.45, credit=0.108),
    # 0.5 kWh, in the baseline at the start of the window.
    "washer": Costs(naive=0.20, optimised=0.10, credit=0.0),
    # The baseline uses the same 0.5 kWh in step 0. Heat gets no credit.
    "boiler": Costs(naive=0.20, optimised=0.10, credit=0.0),
    "heating": Costs(naive=0.20, optimised=0.10, credit=0.0),
    "combi": Costs(naive=0.20, optimised=0.10, credit=0.0),
}

_TOTAL = Costs(naive=2.46, optimised=2.35, credit=0.618)

_FIELDS = {
    "naive": "naive_cost_eur",
    "optimised": "optimised_cost_eur",
    "credit": "soc_credit_eur",
}
_CELLS = [(device, value) for device in _SHARES for value in _FIELDS]


def _case(**wrong: float) -> Case:
    """The household above with the right costs, except those in ``wrong``."""
    costs = {_FIELDS[value]: getattr(_TOTAL, value) for value in _FIELDS}
    costs |= {_FIELDS[value]: eur for value, eur in wrong.items()}
    grid = [-sum(power[t] for _, power, _ in _PLAN.values()) for t in range(4)]
    return Case(
        config=household(**_CONFIG),
        bundle=bundle(4, **_INPUTS),
        result=schedule(grid, _PLAN, **costs),
    )


def test_the_household_has_every_device_type() -> None:
    assert {section for section in DEVICE_SECTIONS} <= set(_CONFIG)
    assert {name for section in DEVICE_SECTIONS for name in _CONFIG[section]} == set(_SHARES)


def test_correct_costs_have_no_violations() -> None:
    assert cost_violations(_case()) == []


@pytest.mark.parametrize("value", _FIELDS)
def test_acc_01_a_wrong_value_is_reported(value: str) -> None:
    case = _case(**{value: getattr(_TOTAL, value) + 0.001})
    assert_costs_break(case, "ACC-01", step=None, field=_FIELDS[value])


@pytest.mark.parametrize(
    ("device", "value"), [c for c in _CELLS if getattr(_SHARES[c[0]], c[1]) != 0.0]
)
def test_a_device_that_is_left_out_is_reported(device: str, value: str) -> None:
    without = getattr(_TOTAL, value) - getattr(_SHARES[device], value)
    assert_costs_break(
        _case(**{value: without}), "ACC-01", step=None, field=_FIELDS[value]
    )


@pytest.mark.parametrize(
    ("device", "value", "eur"),
    [
        # 1.5 kWh of heat, bought back at COP 3 for 0.30 EUR/kWh.
        ("boiler", "credit", 0.15),
        ("heating", "credit", 0.15),
        ("combi", "credit", 0.15),
        # Storage is idle in the baseline, and a charge-only car is not storage.
        ("bat", "naive", 0.40),
        ("van", "naive", 0.40),
        ("car", "credit", 0.30),
    ],
)
def test_a_device_that_does_not_belong_in_a_value_is_reported(
    device: str, value: str, eur: float
) -> None:
    """The device has no share in this value."""
    assert getattr(_SHARES[device], value) == 0.0
    case = _case(**{value: getattr(_TOTAL, value) + eur})
    assert_costs_break(case, "ACC-01", step=None, field=_FIELDS[value])


def test_the_costs_can_be_recomputed_on_their_own() -> None:
    costs = recomputed_costs(_case(naive=0.0, optimised=0.0, credit=0.0))
    assert (costs.naive, costs.optimised, costs.credit) == pytest.approx((2.46, 2.35, 0.618))


# --- Idle schedules ----------------------------------------------------------


def _idle_case() -> Case:
    """A plan that uses 1 kWh from the battery at 0.40 EUR/kWh, idled. The house uses 4 kW."""
    house = ("static_load", [-4.0, -4.0], None)
    costs = {"naive_cost_eur": 0.60, "optimised_cost_eur": 0.24, "soc_credit_eur": -0.27}
    return Case(
        config=household(
            static_loads={"house": {}},
            batteries=_CONFIG["batteries"],
            objectives={"min_dispatch_gain_eur": 0.10},
        ),
        bundle=bundle(2, prices=[0.40, 0.20], load=4.0, battery_inputs={"bat": {"soc_kwh": 5.0}}),
        result=schedule(
            [4.0, 4.0],
            {"house": house, "bat": ("battery", [0.0, 0.0], [5.0, 5.0])},
            dispatch_suppressed=True,
            idle_cost_eur=0.60,
            **costs,
        ),
        # 1 kWh from the cells gives the house 0.9 kWh, which is 3.6 kW in step 0.
        solved=schedule(
            [0.4, 4.0], {"house": house, "bat": ("battery", [3.6, 0.0], [4.0, 4.0])}, **costs
        ),
    )


def test_an_idle_schedule_reports_the_costs_of_the_solve() -> None:
    """They say why the solve was not carried out."""
    case = _idle_case()
    assert cost_violations(case) == []
    # Carrying out the idle schedule costs what the baseline does.
    assert grid_cost_eur(case.bundle, case.result.schedule) == pytest.approx(0.60)


def _alone(section: str, settings: dict[str, Any], **inputs: Any) -> tuple[Any, Any]:
    """A 1 kW house with one other device, and its inputs for an hour."""
    config = household(static_loads={"house": {}}, **{section: {"device": settings}})
    return config, bundle(4, load=1.0, **inputs)


def _baseline_eur(config: Any, inputs: Any, kind: str, power: list[float]) -> float:
    """What the validator gives as baseline for a plan with this power."""
    grid = [1.0 - kw for kw in power]
    devices = {
        "house": ("static_load", [-1.0] * 4, None),
        "device": (kind, power, [5.0, 5.0, 5.5, 6.0]),
    }
    return recomputed_costs(Case(config, inputs, schedule(grid, devices))).naive


@pytest.mark.parametrize(
    ("section", "kind", "settings", "power", "expected"),
    [
        # 1 kWh takes two steps at 2 kW: 0.5 x 0.40 + 0.5 x 0.30.
        ("thermal_boilers", "thermal_boiler", _CONFIG["thermal_boilers"]["boiler"], 2.0, 0.35),
        # The top stage draws 3 kW, so 0.75 kWh and then the other 0.25 kWh.
        (
            "space_heating_hps",
            "space_heating_hp",
            {
                "stages": [
                    {"elec_kw": 0.0, "cop": 0.0},
                    {"elec_kw": 1.0, "cop": 4.0},
                    {"elec_kw": 3.0, "cop": 3.0},
                ]
            },
            2.0,
            0.375,
        ),
    ],
)
def test_the_baseline_heats_at_the_most_that_the_device_can_draw(
    section: str, kind: str, settings: dict[str, Any], power: float, expected: float
) -> None:
    inputs = {
        "thermal_boiler_inputs": {"device": {"current_temp_c": 50.0}},
        "space_heating_inputs": {"device": {"heat_needed_kwh": 1.0}},
    }
    config, prices = _alone(section, settings, prices=[0.40, 0.30, 0.20, 0.10], **inputs)
    house = 0.25
    cost = _baseline_eur(config, prices, kind, [0.0, 0.0, -power, -power])
    assert cost == pytest.approx(house + expected)


def test_the_baseline_charges_a_car_from_the_start_of_its_window() -> None:
    """The example of ticket 07: 1 kWh may be charged from the third step only."""
    car = {"soc_kwh": 5.0, "available": True, "window_earliest": T0 + _steps(2)}
    config, inputs = _alone(
        "ev_chargers",
        _CONFIG["ev_chargers"]["car"],
        prices=[0.10, 0.10, 0.30, 0.30],
        ev_inputs={"device": car},
    )
    assert _baseline_eur(config, inputs, "ev_charger", [0.0, 0.0, -2.0, -2.0]) == pytest.approx(0.50)


def test_an_efficiency_curve_is_weighted_by_power() -> None:
    """1 kWh more in the cells gives 0.94 kWh, as with segments of 1 kW and 4 kW."""
    config, inputs = _alone(
        "batteries",
        {
            "capacity_kwh": 10.0,
            "charge_efficiency_curve": _CURVE,
            "discharge_efficiency_curve": _CURVE,
        },
        prices=0.30,
        battery_inputs={"device": {"soc_kwh": 5.0}},
    )
    devices = {"device": ("battery", [0.0] * 4, [6.0] * 4)}
    costs = recomputed_costs(Case(config, inputs, schedule([1.0] * 4, devices)))
    assert costs.credit == pytest.approx(0.30 * 0.94)


def test_an_idle_schedule_that_reports_its_own_cost_is_reported() -> None:
    case = _idle_case()
    case.result.optimised_cost_eur = 0.60
    assert_costs_break(case, "ACC-01", step=None, field="optimised_cost_eur")


def test_the_costs_of_an_idle_schedule_need_the_solve() -> None:
    """Without it the rule fails, instead of passing unchecked."""
    case = _idle_case()
    case = Case(case.config, case.bundle, case.result)
    assert_costs_break(case, "ACC-01", step=None, field="the costs cannot be recomputed")


def test_acc_02_an_idled_plan_that_reaches_the_threshold_is_reported() -> None:
    """The idle schedule costs 0.60 EUR and the plan 0.24 + 0.27, so the gain is 0.09 EUR."""
    case = _idle_case()
    case.config.objectives.min_dispatch_gain_eur = 0.08
    assert_costs_break(case, "ACC-02", step=None, field="the plan is 0.090000 EUR better")


def test_acc_02_only_balanced_keeps_a_plan_that_imports_less() -> None:
    """The plan imports 1.1 kWh instead of 2 kWh, and the sun refills its battery in step 1."""
    case = _idle_case()
    assert case.solved is not None
    case.solved.schedule[1].devices["bat"].soc_kwh = 5.0
    case.result.soc_credit_eur = 0.0
    case.config.objectives.min_dispatch_gain_eur = 0.50
    assert not cost_violations(case)

    case.bundle.strategy = "balanced"
    assert_costs_break(case, "ACC-02", step=None, field="the plan imports 0.900000 kWh less")


def test_acc_02_balanced_needs_the_threshold_to_empty_a_battery() -> None:
    """The plan imports 0.9 kWh less, but takes 1 kWh out of the battery."""
    case = _idle_case()
    case.bundle.strategy = "balanced"
    assert not cost_violations(case)

    case.config.objectives.min_dispatch_gain_eur = 0.08
    assert_costs_break(case, "ACC-02", step=None, field="the plan is 0.090000 EUR better")


def test_acc_02_balanced_keeps_a_plan_that_stores_sun() -> None:
    """The import is the same, and the battery ends with 0.5 kWh more, worth 0.135 EUR."""
    case = _idle_case()
    case.bundle.strategy = "balanced"
    assert case.solved is not None
    case.solved.schedule[0].grid_import_kw = 4.0
    for step in case.solved.schedule:
        step.devices["bat"].soc_kwh = 5.5
    case.result.optimised_cost_eur, case.result.soc_credit_eur = 0.60, 0.135
    case.config.objectives.min_dispatch_gain_eur = 0.20
    assert_costs_break(case, "ACC-02", step=None, field="the plan imports 0.500000 kWh less")


def test_acc_02_balanced_needs_the_threshold_when_the_import_is_the_same() -> None:
    """The battery takes back its 1 kWh in the second step, for 0.42 instead of 0.60 EUR."""
    case = _idle_case()
    case.bundle.strategy = "balanced"
    assert case.solved is not None
    first, second = case.solved.schedule
    first.grid_import_kw, second.grid_import_kw = 0.4, 7.6
    second.devices["bat"].soc_kwh = 5.0
    case.result.optimised_cost_eur, case.result.soc_credit_eur = 0.42, 0.0

    case.config.objectives.min_dispatch_gain_eur = 0.19
    assert not cost_violations(case)

    case.config.objectives.min_dispatch_gain_eur = 0.17
    assert_costs_break(case, "ACC-02", step=None, field="the plan is 0.180000 EUR better")


def test_acc_02_minimize_consumption_is_never_idled() -> None:
    case = _idle_case()
    case.bundle.strategy = "minimize_consumption"
    case.result.idle_cost_eur = None
    assert_costs_break(case, "ACC-02", step=None, field="a plan of minimize_consumption is never idled")


@pytest.mark.parametrize("idled", [True, False])
@pytest.mark.parametrize("wrong", [0.24, math.nan])
def test_acc_03_a_wrong_cost_of_idling_is_reported(idled: bool, wrong: float) -> None:
    """With the battery at rest the 4 kW house pays 0.40 + 0.20 EUR/kWh for 1 kWh each."""
    case = _idle_case()
    case.config.objectives.min_dispatch_gain_eur = 0.10 if idled else 0.05
    if not idled:
        assert case.solved is not None
        carried_out = case.solved.model_copy(update={"idle_cost_eur": 0.60})
        case = Case(case.config, case.bundle, carried_out)
    assert not cost_violations(case)

    case.result.idle_cost_eur = wrong
    assert_costs_break(case, "ACC-03", step=None, field="idle_cost_eur is")


def test_acc_03_the_panels_of_a_hybrid_inverter_deliver_while_idling() -> None:
    """2 kW of sun gives 1.8 kW, so a 4 kW house buys 0.55 kWh in a step at 0.40 EUR/kWh."""
    config = household(
        static_loads={"house": {}},
        hybrid_inverters={"device": _CONFIG["hybrid_inverters"]["hybrid"]},
    )
    sun = {"device": {"soc_kwh": 5.0, "pv_forecast_kw": [2.0]}}
    devices = {"house": ("static_load", [-4.0], None), "device": ("hybrid_inverter", [4.0], [4.0])}
    case = Case(
        config,
        bundle(1, prices=0.40, load=4.0, hybrid_inverter_inputs=sun),
        schedule([0.0], devices),
    )
    assert grid_cost_eur(case.bundle, idle_schedule(case)) == pytest.approx(0.22)


def test_acc_03_an_idled_plan_needs_the_cost_of_idling() -> None:
    case = _idle_case()
    case.result.idle_cost_eur = None
    assert_costs_break(case, "ACC-03", step=None, field="idle_cost_eur is missing")


@pytest.mark.parametrize(("strategy", "threshold"), [("minimize_consumption", 0.1), ("balanced", 0.0)])
def test_acc_03_there_is_no_cost_of_idling_without_a_comparison(
    strategy: str, threshold: float
) -> None:
    case = _idle_case()
    assert case.solved is not None
    case.bundle.strategy = strategy
    case.config.objectives.min_dispatch_gain_eur = threshold
    case = Case(case.config, case.bundle, case.solved)
    assert not cost_violations(case)

    case.result.idle_cost_eur = 0.60
    assert_costs_break(case, "ACC-03", step=None, field="idle_cost_eur is 0.600000 EUR, but no plan is idled")


def test_storage_without_a_final_charge_is_reported() -> None:
    case = _case()
    case.result.schedule[-1].devices["bat"].soc_kwh = None
    assert_costs_break(case, "ACC-01", step=None, field="the costs cannot be recomputed: bat")


# --- Solved households -------------------------------------------------------

_TWO_SEGMENTS = [{"power_max_kw": 2.0, "efficiency": 0.8}, {"power_max_kw": 4.0, "efficiency": 1.0}]

# Config and inputs that replace a part of the household with every device type.
_VARIANTS: dict[str, tuple[dict[str, Any], dict[str, Any]]] = {
    "every type": ({}, {}),
    "surplus at a negative export price": (
        {"pv_arrays": {"roof": {"max_power_kw": 20.0}}},
        {"pv": 18.0, "export_prices": -0.05},
    ),
    "two arrays above their ceiling": (
        {
            "pv_arrays": {
                "roof": {"max_power_kw": 9.0, "production_stages": [0.0, 1.5, 3.0]},
                "shed": {"max_power_kw": 1.0},
            }
        },
        {"pv": 8.0, "pv_forecasts": {"roof": [6.0] * 4, "shed": [2.0] * 4}},
    ),
    "hybrid panels above their limit": (
        {},
        {"hybrid_inverter_inputs": {"hybrid": {"soc_kwh": 5.0, "pv_forecast_kw": [6.0, -1, 2, 2]}}},
    ),
    "battery with an efficiency curve": (
        {
            "batteries": {
                "bat": {
                    "capacity_kwh": 10.0,
                    "charge_efficiency_curve": _CURVE,
                    "discharge_efficiency_curve": _CURVE,
                }
            }
        },
        {},
    ),
    "battery and van with two segments": (
        {
            "batteries": {
                "bat": {
                    "capacity_kwh": 10.0,
                    "charge_segments": _TWO_SEGMENTS,
                    "discharge_segments": _TWO_SEGMENTS,
                }
            },
            "ev_chargers": _CONFIG["ev_chargers"]
            | {
                "van": {
                    "capacity_kwh": 50.0,
                    "charge_segments": _TWO_SEGMENTS,
                    "discharge_segments": _TWO_SEGMENTS,
                }
            },
        },
        {},
    ),
    "car that tapers, on two segments": (
        {
            "ev_chargers": _CONFIG["ev_chargers"]
            | {
                "car": {
                    "capacity_kwh": 50.0,
                    "charge_segments": _TWO_SEGMENTS,
                    "reduce_charge_above_soc_kwh": 40.0,
                    "reduce_charge_min_kw": 1.0,
                }
            }
        },
        {
            "ev_inputs": _INPUTS["ev_inputs"]
            | {
                "car": {
                    "soc_kwh": 44.0,
                    "available": True,
                    "target_soc_kwh": 45.5,
                    "window_latest": T0 + _steps(4),
                }
            }
        },
    ),
    # The state of charge of an unplugged car means nothing. It reads as the
    # minimum, 10 kWh, which looks like 5 kWh of charging.
    "unplugged cars": (
        {
            "ev_chargers": {
                name: car | {"min_soc_kwh": 10.0} for name, car in _CONFIG["ev_chargers"].items()
            }
        },
        {"ev_inputs": {name: {"soc_kwh": 5.0, "available": False} for name in ("car", "van")}},
    ),
    # It may charge from step 2 on, because step 1 begins before the window.
    "car with a window that opens during step 1": (
        {},
        {
            "ev_inputs": _INPUTS["ev_inputs"]
            | {
                "car": {
                    "soc_kwh": 5.0,
                    "available": True,
                    "target_soc_kwh": 6.5,
                    "window_earliest": T0 + _steps(1.5),
                    "window_latest": T0 + _steps(4),
                }
            }
        },
    ),
    "heat pump with power stages": (
        {
            "space_heating_hps": {
                "heating": {
                    "stages": [
                        {"elec_kw": 0.0, "cop": 0.0},
                        {"elec_kw": 1.0, "cop": 4.0},
                        {"elec_kw": 3.0, "cop": 3.0},
                    ],
                    "min_run_steps": 1,
                }
            }
        },
        {"space_heating_inputs": {"heating": {"heat_needed_kwh": 5.0}}},
    ),
    "washer already running": (
        {"deferrable_loads": {"washer": {"power_profile": [2.0, 1.0, 3.0]}}},
        {"deferrable_start_times": {"washer": T0 - _steps(1)}},
    ),
    "washer committed": (
        {"deferrable_loads": {"washer": {"power_profile": [2.0, 1.0]}}},
        {"deferrable_start_times": {"washer": T0 + _steps(1)}},
    ),
    "washer after an earlier run": (
        {"deferrable_loads": {"washer": {"power_profile": [2.0, 1.0]}}},
        {"deferrable_start_times": {"washer": T0 - _steps(9)}},
    ),
    "washer with a window that opens during step 1": (
        {"deferrable_loads": {"washer": {"power_profile": [2.0, 1.0]}}},
        {"deferrable_windows": {"washer": {"earliest": T0 + _steps(1.5), "latest": T0 + _steps(4)}}},
    ),
    "washer without room in its window": (
        {"deferrable_loads": {"washer": {"power_profile": [2.0, 1.0]}}},
        {"deferrable_windows": {"washer": {"earliest": T0, "latest": T0 + _steps(1)}}},
    ),
}


def _solved(variant: str) -> Case:
    config, inputs = _VARIANTS[variant]
    cars = _INPUTS["ev_inputs"]["car"] | {
        "target_soc_kwh": 6.0,
        "window_latest": T0 + _steps(4),
    }
    defaults = _INPUTS | {"ev_inputs": _INPUTS["ev_inputs"] | {"car": cars}}
    return solve(household(**(_CONFIG | config)), bundle(4, **(defaults | inputs)))


@pytest.mark.parametrize("variant", _VARIANTS)
def test_the_costs_of_a_solved_household_match(variant: str) -> None:
    case = _solved(variant)
    assert case.result.solve_status == "optimal"
    assert cost_violations(case) == []


def test_the_solved_household_uses_every_device() -> None:
    """A device at rest adds nothing, so leaving it out would go unnoticed."""
    case = _solved("every type")
    for device in _PLAN:
        assert any(abs(setpoint.kw) > 0.1 for _, setpoint in case.setpoints(device)), device
    for device, inputs in (
        ("bat", case.bundle.battery_inputs),
        ("van", case.bundle.ev_inputs),
        ("hybrid", case.bundle.hybrid_inverter_inputs),
    ):
        final = case.result.schedule[-1].devices[device].soc_kwh
        assert final is not None and abs(final - inputs[device].soc_kwh) > 0.1, device


def test_the_idle_version_of_a_solved_household_matches() -> None:
    # No deadline and no window, because those rule out idling.
    inputs = {k: v for k, v in _INPUTS.items() if k != "deferrable_windows"}
    case = idle_version(solve(household(**_CONFIG), bundle(4, **inputs)))
    assert case.result.dispatch_suppressed
    assert cost_violations(case) == []


# --- A departure target that CBC got wrong with its preprocessing --------------


def _solved_departure(target_kwh: float) -> Case:
    """A car at 5 kWh that must reach ``target_kwh`` in an hour, on a 4 kW lossless charger.

    The house uses 1 kW. Import costs 0.10 EUR/kWh in the first half hour and
    0.30 in the second, so the car should charge in the first.
    """
    car = {"soc_kwh": 5.0, "available": True, "target_soc_kwh": target_kwh}
    return solve(
        household(
            static_loads={"house": {}},
            ev_chargers={"car": {"capacity_kwh": 50.0, "charge_segments": _segments(1.0)}},
        ),
        bundle(
            4,
            prices=[0.10, 0.10, 0.30, 0.30],
            load=1.0,
            ev_inputs={"car": car | {"window_latest": T0 + _steps(4)}},
        ),
    )


def test_a_solved_departure_target_is_valid() -> None:
    """The car was planned at 5 kW on its 4 kW charger."""
    assert_valid(_solved_departure(6.0))


def test_a_solved_departure_target_uses_the_cheap_hours() -> None:
    """The car was planned in the expensive half hour, for 0.35 EUR, as the optimal plan."""
    case = _solved_departure(5.5)
    # 1 kWh for the house costs 0.20 EUR, and 0.5 kWh for the car 0.05 EUR.
    assert case.result.optimised_cost_eur <= 0.25 * 1.005


# --- Idle hybrid inverter -----------------------------------------------------


def test_an_idle_hybrid_inverter_still_uses_its_panels() -> None:
    """The battery is full, so the plan is the baseline: 1.8 of the 4 kW comes from the panels."""
    hybrid = _CONFIG["hybrid_inverters"]["hybrid"]
    case = solve(
        household(static_loads={"house": {}}, hybrid_inverters={"hybrid": hybrid}),
        bundle(
            4,
            prices=0.30,
            load=4.0,
            hybrid_inverter_inputs={"hybrid": {"soc_kwh": 10.0, "pv_forecast_kw": [2.0] * 4}},
        ),
    )
    assert case.result.naive_cost_eur == pytest.approx(0.66)
    idle = idle_version(case)
    assert idle.result.dispatch_suppressed
    cost = grid_cost_eur(idle.bundle, idle.result.schedule)
    assert cost == pytest.approx(0.66)
