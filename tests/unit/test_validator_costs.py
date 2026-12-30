"""Tests for the ACC rule of the validator: the three reported costs.

The household below has every device type, and its costs are worked out by hand
per device. That shows two things: the validator arrives at the same totals, and
a report that leaves out one device type is rejected.

Four steps of a quarter hour. Import costs 0.40, 0.40, 0.20 and 0.20 EUR/kWh,
0.30 on average. The house imports in every step, in the plan and in the
baseline, so the total is the sum of what each device adds.
"""

from datetime import timedelta
from typing import Any

import pytest

from tests.validator import Case, KnownFault, assert_valid
from tests.validator.rules.balance import DEVICE_SECTIONS
from tests.validator.rules.costs import Costs, grid_cost_eur, recomputed_costs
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
    # Heat is in the plan only: no baseline and no credit today (ticket 16).
    "boiler": Costs(naive=0.0, optimised=0.10, credit=0.0),
    "heating": Costs(naive=0.0, optimised=0.10, credit=0.0),
    "combi": Costs(naive=0.0, optimised=0.10, credit=0.0),
}

_TOTAL = Costs(naive=1.86, optimised=2.35, credit=0.618)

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
        # What the baseline would cost with the heat of the plan, run at once.
        ("boiler", "naive", 0.20),
        ("heating", "naive", 0.20),
        ("combi", "naive", 0.20),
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
    """These record current behaviour: the device has no share in this value."""
    assert getattr(_SHARES[device], value) == 0.0
    case = _case(**{value: getattr(_TOTAL, value) + eur})
    assert_costs_break(case, "ACC-01", step=None, field=_FIELDS[value])


def test_the_costs_can_be_recomputed_on_their_own() -> None:
    costs = recomputed_costs(_case(naive=0.0, optimised=0.0, credit=0.0))
    assert (costs.naive, costs.optimised, costs.credit) == pytest.approx((1.86, 2.35, 0.618))


# --- Idle schedules ----------------------------------------------------------


def _idle_case() -> Case:
    """A plan that uses 1 kWh from the battery at 0.40 EUR/kWh, idled. The house uses 4 kW."""
    house = ("static_load", [-4.0, -4.0], None)
    costs = {"naive_cost_eur": 0.60, "optimised_cost_eur": 0.24, "soc_credit_eur": -0.27}
    return Case(
        config=household(static_loads={"house": {}}, batteries=_CONFIG["batteries"]),
        bundle=bundle(2, prices=[0.40, 0.20], load=4.0, battery_inputs={"bat": {"soc_kwh": 5.0}}),
        result=schedule(
            [4.0, 4.0],
            {"house": house, "bat": ("battery", [0.0, 0.0], None)},
            dispatch_suppressed=True,
            **costs,
        ),
        # 1 kWh from the cells gives the house 0.9 kWh, which is 3.6 kW in step 0.
        solved=schedule(
            [0.4, 4.0], {"house": house, "bat": ("battery", [3.6, 0.0], [4.0, 4.0])}, **costs
        ),
    )


def test_an_idle_schedule_reports_the_costs_of_the_solve() -> None:
    """Current behaviour, and a question for the maintainer in ticket 07."""
    case = _idle_case()
    assert cost_violations(case) == []
    # Carrying out the idle schedule costs what the baseline does.
    assert grid_cost_eur(case.bundle, case.result.schedule) == pytest.approx(0.60)


def test_an_idle_schedule_that_reports_its_own_cost_is_reported() -> None:
    case = _idle_case()
    case.result.optimised_cost_eur = 0.60
    assert_costs_break(case, "ACC-01", step=None, field="optimised_cost_eur")


def test_the_costs_of_an_idle_schedule_need_the_solve() -> None:
    """Without it the rule fails, instead of passing unchecked."""
    case = _idle_case()
    case = Case(case.config, case.bundle, case.result)
    assert_costs_break(case, "ACC-01", step=None, field="the costs cannot be recomputed")


def test_storage_without_a_final_charge_is_reported() -> None:
    case = _case()
    case.result.schedule[-1].devices["bat"].soc_kwh = None
    assert_costs_break(case, "ACC-01", step=None, field="the costs cannot be recomputed: bat")


# --- Solved households -------------------------------------------------------

_CURVE = [{"power_kw": p, "efficiency": e} for p, e in ((0.0, 0.80), (1.0, 0.90), (5.0, 0.95))]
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


# --- Solver fault (ticket 39) -------------------------------------------------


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


@pytest.mark.xfail(
    strict=True, raises=KnownFault, reason="CBC charges at 5 kW on a 4 kW charger (ticket 39)"
)
def test_a_solved_departure_target_is_valid() -> None:
    assert_valid(_solved_departure(6.0), known_faults={"BAL-01", "EV-02", "EV-03"})


@pytest.mark.xfail(
    strict=True, raises=KnownFault, reason="CBC calls a needlessly expensive plan optimal (ticket 39)"
)
def test_a_solved_departure_target_uses_the_cheap_hours() -> None:
    case = _solved_departure(5.5)
    # 1 kWh for the house costs 0.20 EUR, and 0.5 kWh for the car 0.05 EUR.
    if case.result.optimised_cost_eur > 0.25 * 1.005:
        raise KnownFault(f"{case.result.optimised_cost_eur:.4f} EUR, but 0.25 EUR is possible")


# --- Idle hybrid inverter (ticket 47) ------------------------------------------


@pytest.mark.xfail(
    strict=True, raises=KnownFault, reason="idling a hybrid inverter stops its panels (ticket 47)"
)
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
    if cost > 0.66 + 1e-6:
        raise KnownFault(f"idling costs {cost:.2f} EUR, and the baseline 0.66 EUR")
