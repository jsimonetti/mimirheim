"""Tests for loads and panels that need more than the grid connection may carry.

Their power is no decision, so the limit cannot always be kept. The house still
gets a schedule. It exceeds the limit only where those devices need it, and the
rest of the house makes the excess as small as it can. No other device may use
the extra room, whatever it would earn.

Every case goes through ``build_and_solve`` and the validator. The expected
excess is worked out by hand in the comments. The battery and the car have no
losses, and 4 kW is 1 kWh in a step.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from datetime import timedelta
from typing import Any

import pytest

from mimirheim.core.solver_backend import HighsSolverBackend
from tests.validator import Case, assert_valid
from tests.validator_support import T0, arbitrated, bundle, household, idle_version, solve

# So high that a penalty with a fixed weight would lose from it.
_EXTREME = 1e5

_SEGMENT = [{"power_max_kw": 4.0, "efficiency": 1.0}]
_BATTERY = {"capacity_kwh": 1.0, "charge_segments": _SEGMENT, "discharge_segments": _SEGMENT}
_LIMITS = ["connection", "cap"]
_STRATEGIES = ["minimize_cost", "minimize_consumption", "balanced"]


def _house(
    net_kw: Sequence[float],
    *,
    limit: str = "connection",
    kw: float = 1.0,
    soc: float | None = None,
    prices: Sequence[float] | float = 0.3,
    export_prices: Sequence[float] | float = 0.05,
    strategy: str = "minimize_cost",
    sections: dict[str, Any] | None = None,
    more_sun: dict[str, list[float]] | None = None,
    **inputs: Any,
) -> Case:
    """Solve a house with a fixed load (positive) or surplus of panels (negative) per step.

    Both directions have the limit ``kw``, on the connection or as a configured cap.
    With ``soc`` it has a battery with that charge.
    """
    config: dict[str, Any] = {"static_loads": {"load": {}}, "pv_arrays": {"roof": {"max_power_kw": 20.0}}}
    if limit == "connection":
        config["grid"] = {"import_limit_kw": kw, "export_limit_kw": kw}
    else:
        config["constraints"] = {"max_import_kw": kw, "max_export_kw": kw}
    if soc is not None:
        config["batteries"] = {"battery": _BATTERY}
        inputs["battery_inputs"] = {"battery": {"soc_kwh": soc}}
    forecasts = {"roof": [max(0.0, -kw) for kw in net_kw]} | (more_sun or {})
    return solve(
        household(solver={"threads": 1}, **(config | (sections or {}))),
        bundle(
            len(net_kw),
            load=[max(0.0, kw) for kw in net_kw],
            pv=[sum(kw) for kw in zip(*forecasts.values(), strict=True)],
            pv_forecasts=forecasts,
            prices=prices,
            export_prices=export_prices,
            strategy=strategy,
            **inputs,
        ),
    )


def _net(case: Case) -> list[float]:
    """Return the import per step in kW. Negative is export."""
    return [step.grid_import_kw - step.grid_export_kw for step in case.result.schedule]


def _excess(case: Case, kw: float = 1.0) -> float:
    """Return the sum over the steps of the power above the limit, in kW."""
    return sum(max(0.0, abs(net) - kw) for net in _net(case))


def _check(case: Case) -> None:
    assert_valid(arbitrated(case))
    assert_valid(arbitrated(idle_version(case)))


def _warnings(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING]


@pytest.mark.parametrize("limit", _LIMITS)
@pytest.mark.parametrize("sign", [1.0, -1.0], ids=["import", "export"])
def test_a_house_without_a_choice_exceeds_the_limit_where_it_must(
    limit: str, sign: float, caplog: pytest.LogCaptureFixture
) -> None:
    case = _house([0.5, sign * 1.5, sign * 3.0, 0.0], limit=limit)
    assert _net(case) == pytest.approx([0.5, sign * 1.5, sign * 3.0, 0.0], abs=1e-4)
    _check(case)
    [message] = _warnings(caplog)
    direction = "import" if sign > 0 else "export"
    name = f"{direction} limit" if limit == "connection" else f"max_{direction}_kw"
    device = "load" if sign > 0 else "roof"
    # Most above the limit in step 2, at 12:30: 3 kW is 2 kW too much.
    for part in (f"{name} of 1 kW cannot be kept", f"{device} (3.00 kW)", "12:30", "2.00 kW"):
        assert part in message, part


@pytest.mark.parametrize("limit", _LIMITS)
@pytest.mark.parametrize("strategy", _STRATEGIES)
@pytest.mark.parametrize("price", [-_EXTREME, 0.3, _EXTREME])
@pytest.mark.parametrize("sign", [1.0, -1.0], ids=["import", "export"])
def test_a_battery_takes_what_it_can(limit: str, strategy: str, price: float, sign: float) -> None:
    """Two steps are 2 kW above the limit, together 1 kWh. The battery can give or take 0.5."""
    net = [sign * 3.0, sign * 3.0, 0.0, 0.0]
    case = _house(
        net, limit=limit, soc=0.5, prices=price, export_prices=price, strategy=strategy
    )
    assert _excess(case) == pytest.approx(2.0, abs=1e-3)
    _check(case)


@pytest.mark.parametrize("limit", _LIMITS)
def test_a_battery_prepares_for_the_excess(limit: str) -> None:
    """It is empty, and can only charge 1 kW in step 0. That is half of what step 1 lacks."""
    case = _house([0.0, 3.0, 0.0], limit=limit, soc=0.0, prices=[_EXTREME, 0.1, 0.1])
    assert _net(case)[:2] == pytest.approx([1.0, 2.0], abs=1e-3)
    _check(case)


@pytest.mark.parametrize("limit", _LIMITS)
def test_no_device_imports_in_the_extra_room(limit: str) -> None:
    """Import earns a fortune, but only the load may pass the limit, and only in its step."""
    leaves = T0 + timedelta(hours=1)
    case = _house(
        [0.0, 3.0, 0.0, 0.0],
        limit=limit,
        prices=-_EXTREME,
        export_prices=-_EXTREME,
        soc=0.0,
        sections={
            "ev_chargers": {"car": {"capacity_kwh": 40.0, "charge_segments": _SEGMENT}},
            "deferrable_loads": {"dishwasher": {"power_profile": [0.5]}},
        },
        ev_inputs={
            "car": {
                "available": True,
                "soc_kwh": 5.0,
                "target_soc_kwh": 30.0,
                "window_latest": leaves,
            }
        },
        deferrable_windows={"dishwasher": {"earliest": T0, "latest": leaves}},
    )
    net = _net(case)
    # The battery can have 0.25 kWh from step 0, which covers 1 kW of the load.
    assert net[1] == pytest.approx(2.0, abs=1e-3)
    assert max(net[0], *net[2:]) <= 1.0 + 1e-4
    assert dict(case.setpoints("car"))[1].kw == pytest.approx(0.0, abs=1e-4)
    # The appliance fits in its window, so it still runs there.
    assert sum(-s.kw for _, s in case.setpoints("dishwasher")) == pytest.approx(0.5, abs=1e-4)
    _check(case)


@pytest.mark.parametrize("limit", _LIMITS)
def test_no_device_exports_in_the_extra_room(limit: str) -> None:
    """Export earns a fortune, but the panels with a switch and the battery stay out of step 1."""
    panels = {
        "roof": {"max_power_kw": 20.0},
        "shed": {"max_power_kw": 5.0, "capabilities": {"power_limit": True}},
    }
    case = _house(
        [0.0, -3.0, 0.0],
        limit=limit,
        prices=_EXTREME,
        export_prices=_EXTREME,
        soc=1.0,
        sections={"pv_arrays": panels},
        more_sun={"shed": [2.0, 2.0, 0.5]},
    )
    net = _net(case)
    # The full battery has room for the 0.25 kWh that it gives in step 0.
    assert net[1] == pytest.approx(-2.0, abs=1e-3)
    assert dict(case.setpoints("shed"))[1].kw == pytest.approx(0.0, abs=1e-4)
    assert min(net[0], net[2]) >= -1.0 - 1e-4
    _check(case)


@pytest.mark.parametrize("load", [[4.0, 6.0], [6.0, 4.0]])
def test_the_connection_goes_before_a_cap(load: list[float]) -> None:
    """A battery with 0.25 kWh can take 1 kW off one step. Only 6 kW is above the connection."""
    case = _house(
        load,
        soc=0.25,
        sections={
            "grid": {"import_limit_kw": 5.0, "export_limit_kw": 5.0},
            "constraints": {"max_import_kw": 2.0},
        },
        prices=[_EXTREME if kw == 4.0 else 0.0 for kw in load],
    )
    assert _net(case) == pytest.approx([min(kw, 5.0) for kw in load], abs=1e-3)
    _check(case)


@pytest.mark.parametrize("limit", _LIMITS)
def test_no_device_adds_to_an_excess_to_lower_a_later_one(limit: str) -> None:
    """A full battery that loses half each way could give 1 kW now to take 4 kW later.

    The total would be smaller, but step 0 would export more than the panels give.
    """
    lossy = [{"power_max_kw": 4.0, "efficiency": 0.5}]
    battery = {"capacity_kwh": 1.0, "charge_segments": lossy, "discharge_segments": lossy}
    case = _house(
        [-3.0, -3.0],
        limit=limit,
        sections={"batteries": {"battery": battery}},
        battery_inputs={"battery": {"soc_kwh": 1.0}},
    )
    assert _net(case) == pytest.approx([-3.0, -3.0], abs=1e-3)
    _check(case)


@pytest.mark.parametrize("limit", _LIMITS)
def test_a_limit_that_a_battery_can_keep_is_kept(
    limit: str, caplog: pytest.LogCaptureFixture
) -> None:
    case = _house([3.0, 0.0], limit=limit, soc=0.5, prices=[-_EXTREME, _EXTREME])
    assert _excess(case) == 0.0
    assert not _warnings(caplog)


@pytest.mark.parametrize("limit", _LIMITS)
def test_a_limit_that_can_be_kept_is_kept_when_another_device_must_give_way(
    limit: str, caplog: pytest.LogCaptureFixture
) -> None:
    """The battery can cover the load or help the car, and the connection goes first."""
    case = _house(
        [3.0, 1.0],
        limit=limit,
        soc=0.5,
        prices=-_EXTREME,
        sections={"ev_chargers": {"car": {"capacity_kwh": 40.0, "charge_segments": _SEGMENT}}},
        ev_inputs={
            "car": {
                "available": True,
                "soc_kwh": 5.0,
                "target_soc_kwh": 6.0,
                "window_latest": T0 + timedelta(minutes=30),
            }
        },
    )
    assert _excess(case) == pytest.approx(0.0, abs=1e-4)
    assert _net(case)[0] <= 1.0 + 1e-4
    [message] = _warnings(caplog)
    assert message.startswith("car: ")
    _check(case)


def test_a_heat_pump_may_run_to_keep_switched_panels_on() -> None:
    """Export is forbidden, so the panels of 3 kW need a use for all their power.

    The load takes 2.7 kW of it. With the heat pump of 1.5 kW the house imports 1.2 kW,
    and without it the panels must be off and the house imports 2.7 kW.
    """
    case = _house(
        [2.7],
        sections={
            "grid": {"import_limit_kw": 1.0, "export_limit_kw": 0.0},
            "pv_arrays": {
                "roof": {"max_power_kw": 20.0},
                "shed": {"max_power_kw": 5.0, "capabilities": {"on_off": True}},
            },
            "space_heating_hps": {"hp": {"elec_power_kw": 1.5, "cop": 4.0, "min_run_steps": 0}},
        },
        more_sun={"shed": [3.0]},
        space_heating_inputs={"hp": {"heat_needed_kwh": 1.5}},
    )
    assert _net(case) == pytest.approx([1.2], abs=1e-3)
    _check(case)


def test_a_full_battery_may_give_first_to_take_more_later() -> None:
    """The car takes 1 kW in step 0, so the battery can give that and still not add to the sun.

    The battery loses half each way: giving 1 kW empties 0.5 kWh, and 4 kW fills that.
    """
    lossy = [{"power_max_kw": 4.0, "efficiency": 0.5}]
    case = _house(
        [-3.0, -6.0],
        sections={
            "batteries": {
                "battery": {"capacity_kwh": 1.0, "charge_segments": lossy, "discharge_segments": lossy}
            },
            "ev_chargers": {
                "car": {"capacity_kwh": 40.0, "charge_segments": [{"power_max_kw": 1.0, "efficiency": 1.0}]}
            },
        },
        battery_inputs={"battery": {"soc_kwh": 1.0}},
        ev_inputs={
            "car": {
                "available": True,
                "soc_kwh": 5.0,
                "target_soc_kwh": 5.0,
                "window_latest": T0 + timedelta(minutes=15),
            }
        },
    )
    assert _net(case) == pytest.approx([-3.0, -2.0], abs=1e-3)
    _check(case)


@pytest.mark.parametrize("limit", _LIMITS)
@pytest.mark.parametrize("steps_without_sun", [0, 1, 2])
@pytest.mark.parametrize("dear_step", [1, 2, 3])
def test_of_equal_excesses_the_one_that_keeps_a_tank_warm_is_chosen(
    limit: str, steps_without_sun: int, dear_step: int
) -> None:
    """One step of heat fits in the tank, and it can take 2 kW of the sun in step 1, 2 or 3.

    The excess is then 4 kW whichever it is. Without heat the tank cools by 1 K per step,
    so it is below 50 C from step 0. Only heat in step 1 has it warm again that soon.
    The steps after the sun change nothing, but a solver that is free to choose a step
    can choose another one for each length.
    """
    boiler = {
        "volume_liters": 100.0,
        "elec_power_kw": 2.0,
        "setpoint_c": 54.0,
        "min_temp_c": 50.0,
        "cooling_rate_k_per_hour": 4.0,
    }
    case = _house(
        [0.0, -3.0, -3.0, -3.0] + [0.0] * steps_without_sun,
        limit=limit,
        # Selling the sun of this step would earn a fortune.
        export_prices=[_EXTREME if t == dear_step else 0.0 for t in range(4 + steps_without_sun)],
        sections={"thermal_boilers": {"boiler": boiler}},
        thermal_boiler_inputs={"boiler": {"current_temp_c": 50.5}},
    )
    assert _excess(case) == pytest.approx(4.0, abs=1e-3)
    heated = [-setpoint.kw for _, setpoint in case.setpoints("boiler")]
    assert heated[:4] == pytest.approx([0.0, 2.0, 0.0, 0.0], abs=1e-4)
    _check(case)


@pytest.mark.parametrize("limit", _LIMITS)
def test_prices_do_not_move_an_excess(limit: str) -> None:
    """The battery can take 2 kW in one of two steps, or a part of it in each."""

    def excess_per_step(prices: list[float]) -> list[float]:
        case = _house([-3.0, -3.0], limit=limit, soc=0.5, export_prices=prices)
        return [max(0.0, -net - 1.0) for net in _net(case)]

    first_dear = excess_per_step([_EXTREME, 0.0])
    assert sum(first_dear) == pytest.approx(2.0, abs=1e-3)
    assert excess_per_step([0.0, _EXTREME]) == pytest.approx(first_dear, abs=1e-3)


def test_without_a_proof_the_warning_says_so(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    real_solve = HighsSolverBackend.solve

    def never_sure(self: HighsSolverBackend, *args: Any, **kwargs: Any) -> str:
        status = real_solve(self, *args, **kwargs)
        self.last_status_proved_infeasible = False
        return "feasible" if status == "optimal" else status

    monkeypatch.setattr(HighsSolverBackend, "solve", never_sure)
    case = _house([3.0, 0.0])
    assert _net(case)[0] == pytest.approx(3.0, abs=1e-4)
    [message] = _warnings(caplog)
    assert "is not kept" in message
    assert "no proof that it cannot be kept" in message
