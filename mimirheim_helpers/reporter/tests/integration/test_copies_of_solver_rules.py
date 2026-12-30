"""Compare the reporter's copies of solver rules with the originals in mimirheim.

Helpers must not import mimirheim, so the reporter has its own version of a few
rules. This test may import both, and calls each pair with the same input. It
runs no solver. ``test_household_against_solver.py`` checks a whole page against
one real solve, which does not reach every case of each rule.
"""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest

from mimirheim.config.schema import BatteryConfig, EvConfig
from mimirheim.core.steps import STEP_HOURS, first_step_from
from mimirheim.devices.baseline import from_first_step
from mimirheim.devices.derating import ceiling_kw
from mimirheim.devices.efficiency import average_discharge_efficiency
from mimirheim.devices.ev import charge_derate_line, max_charge_energy_kwh
from reporter.baseline import _first_step, ev_full_rate, naive_flexible_kw
from reporter.household import _avg_efficiency

SOLVE = datetime(2026, 6, 1, 12, tzinfo=UTC)

# The efficient segment is not the first one, because the order matters.
SEGMENTS = [{"power_max_kw": 4.0, "efficiency": 0.88}, {"power_max_kw": 7.0, "efficiency": 0.95}]
CURVE = [
    {"power_kw": 0.0, "efficiency": 0.80},
    {"power_kw": 1.0, "efficiency": 0.90},
    {"power_kw": 5.0, "efficiency": 0.95},
]


@pytest.mark.parametrize(
    "derating", [{}, {"reduce_charge_above_soc_kwh": 40.0, "reduce_charge_min_kw": 1.5}]
)
def test_the_charge_limit_of_a_car(derating: dict[str, float]) -> None:
    """From empty to above the capacity, where a measurement can lie."""
    car = EvConfig.model_validate({"capacity_kwh": 50.0, "charge_segments": SEGMENTS} | derating)
    for soc_kwh in [0.0, 20.0, 39.9, 40.0, 40.1, 43.0, 47.5, 50.0, 51.0, 60.0]:
        power_kw = ceiling_kw(charge_derate_line(car), 11.0, 0.0, soc_kwh)
        energy_kwh = max_charge_energy_kwh(car, soc_kwh, STEP_HOURS)
        copy = ev_full_rate(car.model_dump(), soc_kwh, STEP_HOURS)
        assert copy == pytest.approx((power_kw, energy_kwh)), f"at {soc_kwh} kWh"


def test_the_first_step_from_a_time() -> None:
    """Around the start of each step, and before the solve."""
    for step in range(-2, 100):
        for offset in (timedelta(0), timedelta(milliseconds=-1), timedelta(milliseconds=1)):
            time = SOLVE + step * timedelta(minutes=15) + offset
            assert _first_step(time, SOLVE, STEP_HOURS) == first_step_from(time, SOLVE), time


@pytest.mark.parametrize("planned_kw", [[0.0] * 4, [0.0, 0.0, 2.0, 2.0], [0.0, 0.5, 2.0, 1.2]])
def test_heating_in_the_baseline(planned_kw: list[float]) -> None:
    """The electricity of the plan from the first step on, with a partial last step."""
    context: Any = SimpleNamespace(
        T=range(4), dt=STEP_HOURS, solver=SimpleNamespace(var_value=float)
    )
    original = from_first_step(context, lambda t: -planned_kw[t], 2.0)

    dump = {"config": {"thermal_boilers": {"boiler": {"elec_power_kw": 2.0}}}}
    schedule = [{"devices": {"boiler": {"kw": -kw, "type": "thermal_boiler"}}} for kw in planned_kw]
    copy = naive_flexible_kw(dump, schedule, STEP_HOURS, {})

    assert copy == pytest.approx([-kw for kw in original])


@pytest.mark.parametrize("model", ["segments", "efficiency_curve"])
def test_the_average_discharge_efficiency(model: str) -> None:
    values = SEGMENTS if model == "segments" else CURVE
    battery = BatteryConfig.model_validate(
        {"capacity_kwh": 10.0, f"charge_{model}": values, f"discharge_{model}": values}
    )
    segments, curve = battery.discharge_segments, battery.discharge_efficiency_curve
    dump = battery.model_dump()
    copy = _avg_efficiency(dump["discharge_segments"], dump["discharge_efficiency_curve"])
    assert copy == pytest.approx(average_discharge_efficiency(segments, curve))
