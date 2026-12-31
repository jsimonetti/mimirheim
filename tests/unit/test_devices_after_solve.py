"""What devices answer without a solve, for idling and for control arbitration.

``test_post_process.py`` and ``test_control_arbitration.py`` test what is done
with the answers. ``test_device_type_lists.py`` tests that every type answers.
"""

from datetime import timedelta
from typing import Any

import pytest

from mimirheim.config.schema import EfficiencySegment, MimirheimConfig
from mimirheim.core.control_arbitration import assign_control_authority
from mimirheim.core.model_builder import build_and_solve, create_devices
from mimirheim.devices.battery import Battery
from mimirheim.devices.hybrid_inverter import HybridInverterDevice
from mimirheim.devices.pv import PvDevice
from mimirheim.devices.storage import segment_efficiency
from tests.validator_support import T0, bundle, household, schedule

SEGMENTS = [{"power_max_kw": 5.0, "efficiency": 0.95}]
STORE = {"capacity_kwh": 10.0, "min_soc_kwh": 1.0, "charge_segments": SEGMENTS}
BATTERY = STORE | {"discharge_segments": SEGMENTS}
HYBRID = {
    "capacity_kwh": 10.0, "min_soc_kwh": 1.0, "max_charge_kw": 5.0, "max_discharge_kw": 5.0, "max_pv_kw": 5.0,
}  # fmt: skip
ZERO_EXCHANGE = {"capabilities": {"zero_exchange": True}}
V2H = BATTERY | {"capabilities": {"zero_exchange": True, "v2h": True}}


def _must_act(section: str, device: dict[str, Any], field: str, inputs: dict[str, Any]) -> bool:
    config = household(**{section: {"x": device}})
    [created] = create_devices(config)
    return created.must_act(bundle(4, **{field: {"x": inputs}}))


@pytest.mark.parametrize(
    ("soc_kwh", "outside"), [(0.9, True), (0.99995, False), (5.0, False), (10.00005, False), (10.1, True)]
)
def test_storage_outside_its_range_must_act(soc_kwh: float, outside: bool) -> None:
    """A deviation of 1e-4 kWh is rounding of a percentage."""
    car = {"soc_kwh": soc_kwh, "available": True}
    panels = {"soc_kwh": soc_kwh, "pv_forecast_kw": [0.0] * 4}
    assert _must_act("batteries", BATTERY, "battery_inputs", {"soc_kwh": soc_kwh}) is outside
    assert _must_act("hybrid_inverters", HYBRID, "hybrid_inverter_inputs", panels) is outside
    assert _must_act("ev_chargers", BATTERY, "ev_inputs", car) is outside


def test_a_car_must_act_only_if_its_charger_can_help() -> None:
    def must_act(soc_kwh: float, available: bool = True) -> bool:
        inputs = {"soc_kwh": soc_kwh, "available": available}
        return _must_act("ev_chargers", STORE, "ev_inputs", inputs)

    assert must_act(0.5)
    assert not must_act(10.5)  # It cannot discharge.
    assert not must_act(0.5, available=False)


@pytest.mark.parametrize(
    ("opens", "closes", "due"),
    [
        (-60, -15, False),  # It has passed.
        (-60, 15, False),  # Too little is left for the run of two steps.
        (-60, 30, True),  # It is open, and the run still fits.
        (30, 60, True),  # It opens within the horizon.
        (20, 50, False),  # Only one whole step lies inside it.
        (45, 180, False),  # The horizon ends before the run would.
        (60, 180, False),  # It opens after the horizon.
    ],
)
def test_a_load_must_act_only_if_its_run_fits_in_this_horizon(
    opens: int, closes: int, due: bool
) -> None:
    config = household(deferrable_loads={"x": {"power_profile": [1.0, 1.0]}})
    window = {"earliest": T0 + timedelta(minutes=opens), "latest": T0 + timedelta(minutes=closes)}
    inputs = bundle(4, deferrable_windows={"x": window})
    [load] = create_devices(config)
    assert load.must_act(inputs) is due
    planned = [step.devices["x"].kw for step in build_and_solve(inputs, config).schedule]
    assert any(planned) is due


def test_a_window_says_nothing_while_a_load_runs() -> None:
    """A run in progress must go on, also when the window that it started in has passed."""
    config = household(deferrable_loads={"x": {"power_profile": [1.0, 1.0]}})
    passed = {"earliest": T0 - timedelta(hours=2), "latest": T0 - timedelta(hours=1)}
    [load] = create_devices(config)

    def must_act(started_minutes_ago: int) -> bool:
        started = T0 - timedelta(minutes=started_minutes_ago)
        return load.must_act(
            bundle(4, deferrable_windows={"x": passed}, deferrable_start_times={"x": started})
        )

    assert must_act(15)
    assert not must_act(30)


def test_the_efficiency_of_a_segment() -> None:
    segments = [
        EfficiencySegment(power_max_kw=2.0, efficiency=0.96),
        EfficiencySegment(power_max_kw=3.0, efficiency=0.90),
    ]
    found = [segment_efficiency(segments, kw) for kw in (0.0, 2.0, 2.1, 5.0, 9.0)]
    assert found == [0.96, 0.96, 0.90, 0.90, 0.90]


def test_the_headroom_of_panels_is_their_production() -> None:
    config = household(pv_arrays={"pv": {"max_power_kw": 5.0}})
    plan = schedule([0.0, 0.0], {"pv": ("pv", [3.0, 0.0], None)})
    device = PvDevice("pv", config.pv_arrays["pv"])
    assert device.enforcer_headroom_kw(plan, bundle(2), 0.5) == [3.0, 0.0]


def test_a_plan_without_charge_estimates_it_for_a_battery_only() -> None:
    """The net power of a hybrid inverter includes its panels, so its battery may rest."""
    config = household(batteries={"x": BATTERY}, hybrid_inverters={"y": HYBRID})
    inputs = bundle(
        3,
        battery_inputs={"x": {"soc_kwh": 3.0}},
        hybrid_inverter_inputs={"y": {"soc_kwh": 3.0, "pv_forecast_kw": [4.0] * 3}},
    )
    # The battery holds 2 kWh above its minimum, and gives 1 kWh in each step.
    power = [4.0, 4.0, 4.0]
    plan = schedule(
        [0.0] * 3, {"x": ("battery", power, None), "y": ("hybrid_inverter", power, None)}
    )
    battery = Battery("x", config.batteries["x"])
    hybrid = HybridInverterDevice("y", config.hybrid_inverters["y"])
    assert battery.enforcer_headroom_kw(plan, inputs, 0.5) == [9.0, None, None]
    assert None not in hybrid.enforcer_headroom_kw(plan, inputs, 0.5)


def _balances(config: MimirheimConfig, enforcer: str) -> bool | None:
    """Return whether the car ``car`` balances the load while ``enforcer`` enforces."""
    kinds = {"batteries": "battery", "hybrid_inverters": "hybrid_inverter", "ev_chargers": "ev_charger"}
    devices = {
        name: (kinds[section], [0.0], [5.0])
        for section in kinds
        for name in getattr(config, section)
    }
    inputs = bundle(1, ev_inputs={n: {"soc_kwh": 5.0, "available": True} for n in config.ev_chargers})
    [step] = assign_control_authority(schedule([0.0], devices), inputs, config).schedule
    assert [n for n, d in step.devices.items() if d.zero_exchange_active] == [enforcer]
    return step.devices["car"].loadbalance_active


@pytest.mark.parametrize(
    ("section", "device", "balances"),
    [
        ("batteries", BATTERY | ZERO_EXCHANGE, False),
        ("hybrid_inverters", HYBRID | ZERO_EXCHANGE, True),
        ("ev_chargers", V2H, True),
    ],
)
def test_only_a_battery_that_enforces_stops_load_balancing(
    section: str, device: dict[str, Any], balances: bool
) -> None:
    cars = {"car": STORE | {"capabilities": {"loadbalance": True}}}
    sections = {"ev_chargers": cars}
    sections[section] = sections.get(section, {}) | {"other": device}
    assert _balances(household(**sections), "other") is balances


def test_a_charger_without_load_balancing_gets_no_flag() -> None:
    config = household(ev_chargers={"car": STORE}, batteries={"other": BATTERY | ZERO_EXCHANGE})
    assert _balances(config, "other") is None


@pytest.mark.parametrize("capable", [True, False])
@pytest.mark.parametrize(
    ("section", "device", "capabilities", "inputs"),
    [
        ("batteries", BATTERY, {"zero_exchange": True}, {"battery_inputs": {"x": {"soc_kwh": 5.0}}}),
        (
            "ev_chargers",
            BATTERY,
            {"zero_exchange": True, "v2h": True},
            {"ev_inputs": {"x": {"soc_kwh": 5.0, "available": True}}},
        ),
        (
            "hybrid_inverters",
            HYBRID,
            {"zero_exchange": True},
            {"hybrid_inverter_inputs": {"x": {"soc_kwh": 5.0, "pv_forecast_kw": [1.0] * 4}}},
        ),
        ("pv_arrays", {"max_power_kw": 5.0}, {"zero_export": True}, {"pv": 1.0}),
    ],
)
def test_a_solve_leaves_the_zero_exchange_flag_to_arbitration(
    section: str,
    device: dict[str, Any],
    capabilities: dict[str, bool],
    inputs: dict[str, Any],
    capable: bool,
) -> None:
    """False means that the device can do it but does not. None means that it cannot."""
    device = device | ({"capabilities": capabilities} if capable else {})
    result = build_and_solve(bundle(4, **inputs), household(**{section: {"x": device}}))
    expected = False if capable else None
    assert [s.devices["x"].zero_exchange_active for s in result.schedule] == [expected] * 4
