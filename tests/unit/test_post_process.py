"""Unit tests for mimirheim/core/post_process.py.

Tests cover ``apply_gain_threshold`` and its helper logic: suppression
conditions, idle schedule construction, and all bypass guards.

Closed-loop enforcer tests (formerly ``apply_zero_export_flags``) have been
moved to ``tests/unit/test_control_arbitration.py``.
"""

import logging
from datetime import UTC, datetime, timedelta

import pytest

from mimirheim.config.schema import (
    BatteryConfig,
    DeferrableLoadConfig,
    EfficiencySegment,
    EvConfig,
    GridConfig,
    HybridInverterConfig,
    MimirheimConfig,
    MqttConfig,
    ObjectivesConfig,
    OutputsConfig,
)
from mimirheim.core.bundle import (
    BatteryCareStatus,
    BatteryInputs,
    DeviceSetpoint,
    DeferrableWindow,
    EvInputs,
    HybridInverterInputs,
    ScheduleStep,
    SolveBundle,
    SolveResult,
)
from mimirheim.core.post_process import apply_gain_threshold
from tests.validator import Case
from tests.validator.rules.costs import grid_cost_eur
from tests.validator_support import bundle, household, idle_version, solve


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

_NOW = datetime(2025, 6, 1, 12, 0, 0, tzinfo=UTC)
_LATER = _NOW + timedelta(hours=4)


def _seg() -> EfficiencySegment:
    return EfficiencySegment(power_max_kw=5.0, efficiency=0.95)


def _make_config(threshold: float = 0.0) -> MimirheimConfig:
    return MimirheimConfig(
        mqtt=MqttConfig(host="localhost", client_id="test", topic_prefix="mimir"),
        outputs=OutputsConfig(
            schedule="mimir/strategy/schedule",
            current="mimir/strategy/current",
            last_solve="mimir/status/last_solve",
            availability="mimir/status/availability",
        ),
        grid=GridConfig(import_limit_kw=10.0, export_limit_kw=5.0),
        batteries={
            "bat": BatteryConfig(
                capacity_kwh=10.0,
                charge_segments=[_seg()],
                discharge_segments=[_seg()],
            )
        },
        objectives=ObjectivesConfig(min_dispatch_gain_eur=threshold),
    )


def _bundle(
    strategy: str = "minimize_cost",
    ev_inputs: dict | None = None,
    deferrable_windows: dict | None = None,
) -> SolveBundle:
    n = 4  # 4 steps for brevity
    return SolveBundle(
        strategy=strategy,
        solve_time_utc=_NOW,
        horizon_prices=[0.20] * n,
        horizon_export_prices=[0.05] * n,
        horizon_confidence=[1.0] * n,
        pv_forecast=[2.0] * n,
        base_load_forecast=[3.0] * n,
        battery_inputs={"bat": BatteryInputs(soc_kwh=5.0)},
        ev_inputs=ev_inputs or {},
        deferrable_windows=deferrable_windows or {},
    )


def _result(
    naive_cost: float,
    optimised_cost: float,
    strategy: str = "minimize_cost",
    solve_status: str = "optimal",
) -> SolveResult:
    """Build a minimal SolveResult with one schedule step containing battery and PV.

    With the battery idle the house takes 1 kW from the grid, which costs 0.20 EUR
    in the hour of ``_bundle``. Under ``minimize_cost`` the gain is measured from there.
    """
    step = ScheduleStep(
        t=0,
        grid_import_kw=0.5,
        grid_export_kw=0.0,
        devices={
            "bat": DeviceSetpoint(kw=-2.0, type="battery"),
            "pv": DeviceSetpoint(kw=2.0, type="pv"),
            "load": DeviceSetpoint(kw=-3.0, type="static_load"),
        },
    )
    return SolveResult(
        strategy=strategy,
        objective_value=-0.1,
        solve_status=solve_status,
        naive_cost_eur=naive_cost,
        optimised_cost_eur=optimised_cost,
        schedule=[step] * 4,  # repeat the same step for the 4-step horizon
    )


# ---------------------------------------------------------------------------
# No-op cases (suppression must NOT trigger)
# ---------------------------------------------------------------------------


def test_no_suppression_when_threshold_is_zero() -> None:
    """Default threshold of 0.0 must never suppress dispatch."""
    config = _make_config(threshold=0.0)
    res = _result(naive_cost=1.0, optimised_cost=0.99)  # gain = 0.01

    out = apply_gain_threshold(res, _bundle(), config)

    assert out is res
    assert not out.dispatch_suppressed


def test_no_suppression_when_gain_above_threshold() -> None:
    """When gain >= threshold, the result must be returned unchanged."""
    config = _make_config(threshold=0.05)
    res = _result(naive_cost=0.20, optimised_cost=0.10)  # gain = 0.10

    out = apply_gain_threshold(res, _bundle(), config)

    assert out.schedule is res.schedule
    assert not out.dispatch_suppressed


def test_no_suppression_when_gain_equals_threshold() -> None:
    """When gain exactly equals threshold, dispatch should proceed (>= rule)."""
    config = _make_config(threshold=0.05)
    res = _result(naive_cost=0.20, optimised_cost=0.15)  # gain = 0.05

    out = apply_gain_threshold(res, _bundle(), config)

    assert out.schedule is res.schedule
    assert not out.dispatch_suppressed


def test_no_suppression_when_infeasible() -> None:
    """An infeasible solve result must pass through unchanged."""
    config = _make_config(threshold=0.10)
    res = SolveResult(
        strategy="minimize_cost",
        objective_value=0.0,
        solve_status="infeasible",
        naive_cost_eur=1.0,
        optimised_cost_eur=1.0,
        schedule=[],
    )

    out = apply_gain_threshold(res, _bundle(), config)

    assert out is res


def test_no_suppression_for_minimize_consumption_strategy() -> None:
    """The threshold check must not apply to the minimize_consumption strategy."""
    config = _make_config(threshold=1.0)
    res = _result(naive_cost=0.01, optimised_cost=0.00, strategy="minimize_consumption")

    out = apply_gain_threshold(res, _bundle(strategy="minimize_consumption"), config)

    assert out is res
    assert not out.dispatch_suppressed


@pytest.mark.parametrize(
    ("less_kw", "suppressed"),
    [(-0.5, True), (0.0, True), (0.00005, True), (0.0005, False), (0.5, False)],
)
def test_balanced_carries_out_a_plan_that_imports_less_than_idling(
    less_kw: float, suppressed: bool
) -> None:
    """The idle schedule imports 1 kW in every step, and the plan gains no money.

    A difference of 0.00005 kW is within the precision of the solver.
    """
    result = _result(naive_cost=0.0, optimised_cost=0.20, strategy="balanced")
    steps = [
        step.model_copy(update={"grid_import_kw": 1.0 - less_kw}) for step in result.schedule
    ]
    result = result.model_copy(update={"schedule": steps})

    out = apply_gain_threshold(result, _bundle("balanced"), _make_config(threshold=0.10))

    assert out.dispatch_suppressed is suppressed


@pytest.mark.parametrize(
    ("less_kwh", "charged_kwh", "suppressed"),
    [
        pytest.param(0.45, -0.5, True, id="only empties the battery"),
        pytest.param(0.5, -0.5, True, id="only empties a battery without losses"),
        pytest.param(0.0, 0.45, False, id="stores sun"),
        pytest.param(-0.5, 0.45, True, id="fills the battery from the grid"),
        pytest.param(-0.5, 0.5, True, id="fills a battery without losses from the grid"),
        pytest.param(0.9, -0.5, False, id="uses sun and empties the battery"),
        pytest.param(-0.2, 0.45, False, id="stores more sun than it buys"),
    ],
)
def test_balanced_counts_the_change_in_charge_as_import(
    less_kwh: float, charged_kwh: float, suppressed: bool
) -> None:
    out = apply_gain_threshold(
        _importing_less(less_kwh, charged_kwh), _bundle("balanced"), _make_config(threshold=0.10)
    )
    assert out.dispatch_suppressed is suppressed


def _importing_less(less_kwh: float, charged_kwh: float) -> SolveResult:
    """The plan gains no money, so only its import decides. The idle schedule imports 1 kWh."""
    result = _result(naive_cost=0.0, optimised_cost=0.20, strategy="balanced")
    battery = DeviceSetpoint(kw=-2.0, type="battery", soc_kwh=5.0 + charged_kwh)
    steps = [
        step.model_copy(
            update={"grid_import_kw": 1.0 - less_kwh, "devices": step.devices | {"bat": battery}}
        )
        for step in result.schedule
    ]
    return result.model_copy(update={"schedule": steps})


@pytest.mark.parametrize(
    ("less_kwh", "charged_kwh", "decision", "amounts"),
    [
        pytest.param(
            0.45,
            -0.5,
            "publishing idle schedule",
            "-0.450 kWh of import and -0.500 kWh of stored energy",
            id="suppressed",
        ),
        pytest.param(
            -0.2,
            0.45,
            "with stored energy counted the solved schedule imports less",
            "+0.200 kWh of import and +0.450 kWh of stored energy",
            id="carried out",
        ),
    ],
)
def test_the_log_shows_the_import_and_the_stored_energy_that_decided(
    less_kwh: float,
    charged_kwh: float,
    decision: str,
    amounts: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    result = _importing_less(less_kwh, charged_kwh)
    with caplog.at_level(logging.INFO, logger="mimirheim.post_process"):
        apply_gain_threshold(result, _bundle("balanced"), _make_config(threshold=0.10))

    (message,) = [record.getMessage() for record in caplog.records]
    assert message.startswith("Gain 0.0000 EUR is below threshold 0.1000 EUR")
    assert decision in message
    assert amounts in message


# ---------------------------------------------------------------------------
# The gain counts stored energy: solved examples of an hour
# ---------------------------------------------------------------------------


def _solved(
    prices: list[float],
    charge_kw: float,
    discharge_kw: float,
    devices: dict | None = None,
    efficiency: float = 1.0,
    min_soc_kwh: float = 0.0,
    **inputs: object,
) -> Case:
    """A 4 kW house with a battery at 5 of 10 kWh, lossless by default, and a threshold of 0.10 EUR."""
    battery = {
        "capacity_kwh": 10.0,
        "min_soc_kwh": min_soc_kwh,
        "charge_segments": [{"power_max_kw": charge_kw, "efficiency": efficiency}],
        "discharge_segments": [{"power_max_kw": discharge_kw, "efficiency": efficiency}],
    }
    config = household(
        static_loads={"house": {}},
        batteries={"bat": battery},
        objectives={"min_dispatch_gain_eur": 0.10},
        **(devices or {}),
    )
    return solve(
        config,
        bundle(4, prices=prices, load=4.0, battery_inputs={"bat": {"soc_kwh": 5.0}}, **inputs),
    )


def test_energy_that_the_plan_stores_counts_as_gain() -> None:
    """The plan ends with 2 kWh more in the battery, worth 0.395 EUR.

    The cash alone saves only 0.01 EUR.
    """
    case = _solved([0.40, 0.13, 0.13, 0.13], charge_kw=4.0, discharge_kw=4.0)
    assert case.result.naive_cost_eur - case.result.optimised_cost_eur == pytest.approx(0.01)
    assert case.result.soc_credit_eur == pytest.approx(0.395)

    out = apply_gain_threshold(case.result, case.bundle, case.config)

    assert not out.dispatch_suppressed
    assert out.schedule is case.result.schedule


def test_energy_that_the_plan_uses_up_is_not_gain() -> None:
    """The cash saves 0.46 EUR, but the battery loses 1.5 kWh, worth 0.435 EUR."""
    case = _solved([0.30, 0.30, 0.28, 0.28], charge_kw=1.0, discharge_kw=4.0)

    out = apply_gain_threshold(case.result, case.bundle, case.config)

    assert out.dispatch_suppressed
    # It reports the costs of the plan that it replaces, and costs more itself.
    assert (out.naive_cost_eur, out.optimised_cost_eur, out.soc_credit_eur) == pytest.approx(
        (1.16, 0.70, -0.435)
    )
    assert grid_cost_eur(case.bundle, out.schedule) == pytest.approx(1.16)


def test_a_battery_does_not_cycle_when_the_price_never_changes() -> None:
    """A battery without wear cost may be used or kept: both are worth the same.

    The solver can then empty it for nothing, and the threshold prevents that.
    """
    case = _solved([0.30] * 4, charge_kw=4.0, discharge_kw=4.0)

    out = apply_gain_threshold(case.result, case.bundle, case.config)

    assert out.dispatch_suppressed
    assert all(step.devices["bat"].kw == 0.0 for step in out.schedule)


# A heat pump of 4 kW that has to deliver 3 kWh of heat, which takes 1 kWh: one step.
_HEAT_PUMP = {"space_heating_hps": {"hp": {"elec_power_kw": 4.0, "cop": 3.0, "min_run_steps": 1}}}
_HEAT_DEMAND = {"space_heating_inputs": {"hp": {"heat_needed_kwh": 3.0}}}


@pytest.mark.parametrize("strategy", ["minimize_cost", "balanced"])
def test_the_timing_of_heat_is_no_gain_over_idling(strategy: str) -> None:
    """The heat runs at 0.10 instead of 0.60 EUR/kWh, but also in the idle schedule.

    That is 0.50 EUR below the naive baseline. The battery starts empty, and at
    0.2 kW it only moves 0.05 kWh over a difference of 0.50 EUR/kWh, so idling
    loses 0.025 EUR. It has no losses, so both schedules import the same.
    """
    case = _solved(
        [0.60, 0.10, 0.10, 0.60],
        charge_kw=0.2,
        discharge_kw=0.2,
        min_soc_kwh=5.0,
        devices=_HEAT_PUMP,
        strategy=strategy,
        **_HEAT_DEMAND,
    )
    assert case.result.naive_cost_eur - case.result.optimised_cost_eur >= 0.50

    assert apply_gain_threshold(case.result, case.bundle, case.config).dispatch_suppressed


def test_balanced_may_pay_for_self_sufficiency() -> None:
    """Storing the sun costs money, but the house then imports less.

    There is 2 kW of sun for half an hour, and then a house of 2 kW for half an
    hour. Of the 1 kWh of sun, 0.9 x 0.9 = 0.81 kWh comes back. That saves 0.81 x
    0.25 EUR of import and gives up 1 x 0.24 EUR of export: 0.0375 EUR more.
    """
    segment = [{"power_max_kw": 2.0, "efficiency": 0.9}]
    config = household(
        static_loads={"house": {}},
        pv_arrays={"roof": {"max_power_kw": 2.0}},
        batteries={
            "bat": {"capacity_kwh": 10.0, "charge_segments": segment, "discharge_segments": segment}
        },
        objectives={"min_dispatch_gain_eur": 0.10},
    )
    inputs = bundle(
        4,
        strategy="balanced",
        prices=0.25,
        export_prices=0.24,
        load=[0.0, 0.0, 2.0, 2.0],
        pv=[2.0, 2.0, 0.0, 0.0],
        battery_inputs={"bat": {"soc_kwh": 0.0}},
    )
    case = solve(config, inputs)
    idle = idle_version(case).result
    gain = grid_cost_eur(inputs, idle.schedule) - (
        case.result.optimised_cost_eur - case.result.soc_credit_eur
    )
    assert gain == pytest.approx(-0.0375, abs=1e-3)

    assert not apply_gain_threshold(case.result, inputs, config).dispatch_suppressed


def test_a_plan_that_costs_more_than_idling_is_idled() -> None:
    """The empty battery takes 0.9 kWh from the grid only to reach its preferred charge.

    At a price that never changes, 1 kWh of import costs 0.30 EUR, and 0.9 x 0.9
    of it comes back, worth 0.243 EUR. The penalty for a low charge is not money,
    so the gain is -0.057 EUR.
    """
    segment = [{"power_max_kw": 4.0, "efficiency": 0.9}]
    config = household(
        batteries={
            "bat": {
                "capacity_kwh": 10.0,
                "charge_segments": segment,
                "discharge_segments": segment,
                "optimal_lower_soc_kwh": 0.9,
                "soc_low_penalty_eur_per_kwh_h": 1.0,
            }
        },
        objectives={"min_dispatch_gain_eur": 0.10},
    )
    case = solve(config, bundle(4, prices=0.30, battery_inputs={"bat": {"soc_kwh": 0.0}}))
    gain = grid_cost_eur(case.bundle, idle_version(case).result.schedule) - (
        case.result.optimised_cost_eur - case.result.soc_credit_eur
    )
    assert gain == pytest.approx(-0.057)

    assert apply_gain_threshold(case.result, case.bundle, case.config).dispatch_suppressed


def test_nothing_is_suppressed_when_the_plan_has_no_storage_to_idle() -> None:
    """A heat pump keeps its planned power, so the plan and the idle schedule are the same."""
    config = household(
        static_loads={"house": {}}, objectives={"min_dispatch_gain_eur": 0.10}, **_HEAT_PUMP
    )
    case = solve(config, bundle(4, prices=[0.10, 0.10, 0.30, 0.30], load=1.0, **_HEAT_DEMAND))

    out = apply_gain_threshold(case.result, case.bundle, config)

    assert not out.dispatch_suppressed
    # Idling is possible and costs the same as the plan.
    assert out.idle_cost_eur == pytest.approx(case.result.optimised_cost_eur)


def test_a_plan_below_the_naive_baseline_can_still_beat_idling() -> None:
    """The baseline can be out of reach, and then idling costs money.

    The tank of 0.2 kWh per degree starts at its setpoint of 55 C and loses 2 C
    per step. One step of heat adds 5 C, so heat fits from step 2 on, and
    without it the tank is below 48 C after step 3. The baseline heats 1 kWh in
    step 0 at 0.10 EUR/kWh, the plan has to do it at 0.60: 0.50 EUR more. The
    battery saves 0.25 EUR by moving 0.5 kWh from 0.10 to 0.60. The gain is
    -0.25 EUR, but without the battery the same heat costs 0.25 EUR more.
    """
    boiler = {
        "volume_liters": 172.0,
        "elec_power_kw": 4.0,
        "setpoint_c": 55.0,
        "min_temp_c": 48.0,
        "cooling_rate_k_per_hour": 8.0,
        "min_run_steps": 1,
    }
    case = _solved(
        [0.10, 0.10, 0.60, 0.60],
        charge_kw=1.0,
        discharge_kw=1.0,
        devices={"thermal_boilers": {"boiler": boiler}},
        thermal_boiler_inputs={"boiler": {"current_temp_c": 55.0}},
    )
    result = case.result
    gain = result.naive_cost_eur - result.optimised_cost_eur + result.soc_credit_eur
    assert gain == pytest.approx(-0.25, abs=1e-6)

    assert not apply_gain_threshold(result, case.bundle, case.config).dispatch_suppressed


@pytest.mark.parametrize(("threshold", "suppressed"), [(0.10, True), (0.01, False)])
def test_the_cost_of_idling_explains_the_decision(threshold: float, suppressed: bool) -> None:
    """The 4 kW house costs 1.16 EUR with the battery at rest, and 0.70 + 0.435 with the plan."""
    case = _solved([0.30, 0.30, 0.28, 0.28], charge_kw=1.0, discharge_kw=4.0)
    case.config.objectives.min_dispatch_gain_eur = threshold

    out = apply_gain_threshold(case.result, case.bundle, case.config)

    assert out.dispatch_suppressed is suppressed
    assert out.idle_cost_eur == pytest.approx(1.16)
    assert case.result.idle_cost_eur is None


def _config_with_car(threshold: float) -> MimirheimConfig:
    """The standard config plus a 50 kWh car."""
    car = EvConfig(capacity_kwh=50.0, charge_segments=[_seg()])
    return _make_config(threshold=threshold).model_copy(update={"ev_chargers": {"car": car}})


def test_no_suppression_when_ev_has_active_deadline() -> None:
    """Suppression must be bypassed when an EV with a charge deadline is plugged in."""
    config = _config_with_car(threshold=0.50)
    ev = EvInputs(soc_kwh=10.0, available=True, target_soc_kwh=30.0, window_latest=_LATER)
    res = _result(naive_cost=0.10, optimised_cost=0.09)  # gain = 0.01, below threshold

    out = apply_gain_threshold(res, _bundle(ev_inputs={"car": ev}), config)

    assert out is res
    assert not out.dispatch_suppressed


def test_no_suppression_when_ev_has_no_deadline() -> None:
    """An EV without a target SOC or deadline must not bypass suppression."""
    config = _config_with_car(threshold=0.50)
    # EV is available but has no hard deadline
    ev = EvInputs(soc_kwh=10.0, available=True, target_soc_kwh=None, window_latest=None)
    res = _result(naive_cost=0.10, optimised_cost=0.09)  # gain = 0.01, below threshold

    out = apply_gain_threshold(res, _bundle(ev_inputs={"car": ev}), config)

    # EV without deadline: suppression should still trigger
    assert out.dispatch_suppressed


def test_no_suppression_when_ev_deadline_is_past() -> None:
    """An EV whose deadline has already passed must not bypass suppression."""
    config = _config_with_car(threshold=0.50)
    past = _NOW - timedelta(hours=1)
    ev = EvInputs(soc_kwh=10.0, available=True, target_soc_kwh=30.0, window_latest=past)
    res = _result(naive_cost=0.10, optimised_cost=0.09)  # gain below threshold

    out = apply_gain_threshold(res, _bundle(ev_inputs={"car": ev}), config)

    assert out.dispatch_suppressed


def test_no_suppression_when_deferrable_window_active() -> None:
    """Suppression must be bypassed when a deferrable load has an active window."""
    config = _config_with_dishwasher(threshold=0.50)
    window = DeferrableWindow(earliest=_NOW, latest=_LATER)
    res = _result(naive_cost=0.10, optimised_cost=0.09)

    out = apply_gain_threshold(
        res, _bundle(deferrable_windows={"dishwasher": window}), config
    )

    assert out is res
    assert not out.dispatch_suppressed


def _config_with_dishwasher(threshold: float) -> MimirheimConfig:
    """The standard config plus a one-hour dishwasher (four 15-minute steps)."""
    return _make_config(threshold=threshold).model_copy(
        update={"deferrable_loads": {"dishwasher": DeferrableLoadConfig(power_profile=[2.0] * 4)}}
    )


def test_no_suppression_while_a_deferrable_load_is_running() -> None:
    """A load that has started cannot be idled: its run is mandatory.

    The naive baseline draws a running load exactly as the plan does, so its
    cost no longer makes the gain negative. Without this guard a small battery
    gain would publish 0 kW for an appliance that is already running.
    """
    config = _config_with_dishwasher(threshold=0.50)
    bundle = _bundle().model_copy(
        update={"deferrable_start_times": {"dishwasher": _NOW - timedelta(minutes=30)}}
    )
    res = _result(naive_cost=0.10, optimised_cost=0.09)

    out = apply_gain_threshold(res, bundle, config)

    assert out is res


def test_no_suppression_when_a_deferrable_start_is_committed() -> None:
    """A committed future start is mandatory work as well."""
    config = _config_with_dishwasher(threshold=0.50)
    bundle = _bundle().model_copy(
        update={"deferrable_start_times": {"dishwasher": _NOW + timedelta(hours=2)}}
    )
    res = _result(naive_cost=0.10, optimised_cost=0.09)

    out = apply_gain_threshold(res, bundle, config)

    assert out is res


def test_a_finished_deferrable_run_does_not_block_suppression() -> None:
    """A retained start time from a run that has ended is not mandatory work."""
    config = _config_with_dishwasher(threshold=0.50)
    bundle = _bundle().model_copy(
        update={"deferrable_start_times": {"dishwasher": _NOW - timedelta(hours=1)}}
    )
    res = _result(naive_cost=0.10, optimised_cost=0.09)

    out = apply_gain_threshold(res, bundle, config)

    assert out.dispatch_suppressed


# ---------------------------------------------------------------------------
# Suppression cases
# ---------------------------------------------------------------------------


def test_suppression_when_gain_below_threshold() -> None:
    """When gain < threshold, apply_gain_threshold must return a suppressed result."""
    config = _make_config(threshold=0.10)
    res = _result(naive_cost=1.00, optimised_cost=0.97)  # gain = 0.03

    out = apply_gain_threshold(res, _bundle(), config)

    assert out is not res
    assert out.dispatch_suppressed


@pytest.mark.parametrize(("target_kwh", "suppressed"), [(None, True), (0.0, True), (4.0, False)])
def test_only_a_full_charge_target_above_zero_prevents_suppression(
    target_kwh: float | None, suppressed: bool
) -> None:
    """A target of 0 kWh means that no charge is possible, so it requires nothing."""
    step = None if target_kwh is None else 0
    care = BatteryCareStatus(
        floor_kwh=0.0,
        full_target_kwh=10.0,
        deadline_step=0,
        enforced_target_kwh=target_kwh,
        enforced_step=step,
        enforced_hold_steps=step,
    )
    res = _result(naive_cost=1.0, optimised_cost=0.99).model_copy(
        update={"battery_care": {"bat": care}}
    )

    out = apply_gain_threshold(res, _bundle(), _make_config(threshold=0.05))

    assert out.dispatch_suppressed is suppressed


def test_suppressed_result_preserves_cost_figures() -> None:
    """The three costs stay those of the plan that was not carried out."""
    config = _make_config(threshold=0.10)
    res = _result(naive_cost=1.00, optimised_cost=0.97)
    res = res.model_copy(update={"soc_credit_eur": 0.02})

    out = apply_gain_threshold(res, _bundle(), config)

    assert out.naive_cost_eur == pytest.approx(1.00)
    assert out.optimised_cost_eur == pytest.approx(0.97)
    assert out.soc_credit_eur == pytest.approx(0.02)


def test_suppressed_result_preserves_strategy_and_status() -> None:
    """strategy and solve_status must be unchanged in the suppressed result."""
    config = _make_config(threshold=0.10)
    res = _result(naive_cost=1.00, optimised_cost=0.97)

    out = apply_gain_threshold(res, _bundle(), config)

    assert out.strategy == res.strategy
    assert out.solve_status == res.solve_status


# ---------------------------------------------------------------------------
# Idle schedule construction
# ---------------------------------------------------------------------------


def test_idle_schedule_zeros_battery_setpoints() -> None:
    """Suppressed schedule must have kw=0 for all battery setpoints."""
    config = _make_config(threshold=0.10)
    res = _result(naive_cost=1.00, optimised_cost=0.97)

    out = apply_gain_threshold(res, _bundle(), config)

    for step in out.schedule:
        assert step.devices["bat"].kw == pytest.approx(0.0)
        assert step.devices["bat"].type == "battery"


def test_idle_schedule_preserves_pv_setpoints() -> None:
    """PV setpoints must be unchanged in the suppressed schedule."""
    config = _make_config(threshold=0.10)
    original_pv_kw = _result(naive_cost=1.00, optimised_cost=0.97).schedule[0].devices["pv"].kw

    out = apply_gain_threshold(_result(naive_cost=1.00, optimised_cost=0.97), _bundle(), config)

    for step in out.schedule:
        assert step.devices["pv"].kw == pytest.approx(original_pv_kw)


def test_idle_schedule_grid_balance() -> None:
    """Grid import/export in the suppressed schedule must satisfy the power balance.

    With battery zeroed: net_device = pv_kw + load_kw = 2.0 + (-3.0) = -1.0.
    grid_import = max(0, -(-1.0)) = 1.0, grid_export = 0.0.
    """
    config = _make_config(threshold=0.10)
    res = _result(naive_cost=1.00, optimised_cost=0.97)

    out = apply_gain_threshold(res, _bundle(), config)

    for step in out.schedule:
        # pv = +2.0, load = -3.0, bat (zeroed) = 0.0 → net = -1.0 → import 1.0 kW
        assert step.grid_import_kw == pytest.approx(1.0)
        assert step.grid_export_kw == pytest.approx(0.0)


def test_idle_schedule_has_same_length_as_original() -> None:
    """The suppressed schedule must have the same number of steps as the original."""
    config = _make_config(threshold=0.10)
    res = _result(naive_cost=1.00, optimised_cost=0.97)

    out = apply_gain_threshold(res, _bundle(), config)

    assert len(out.schedule) == len(res.schedule)


# ---------------------------------------------------------------------------
# Hybrid inverter in idle schedule
# ---------------------------------------------------------------------------


def _hybrid_case(
    forecast: list[float], load_kw: float = 3.0, soc_kwh: float = 5.0
) -> tuple[SolveResult, SolveBundle, MimirheimConfig]:
    """A small gain, and a hybrid inverter that the plan runs at 3 kW next to a house.

    Its panels peak at 4 kW and the inverter converts at 0.9.
    """
    config = _make_config(threshold=0.10).model_copy(
        update={
            "hybrid_inverters": {
                "hi": HybridInverterConfig(
                    capacity_kwh=10.0,
                    max_charge_kw=5.0,
                    max_discharge_kw=5.0,
                    inverter_efficiency=0.9,
                    max_pv_kw=4.0,
                )
            }
        }
    )
    bundle = _bundle().model_copy(
        update={
            "hybrid_inverter_inputs": {
                "hi": HybridInverterInputs(soc_kwh=soc_kwh, pv_forecast_kw=forecast)
            }
        }
    )
    schedule = [
        ScheduleStep(
            t=t,
            grid_import_kw=max(0.0, load_kw - 3.0),
            grid_export_kw=max(0.0, 3.0 - load_kw),
            devices={
                "hi": DeviceSetpoint(
                    kw=3.0, type="hybrid_inverter", soc_kwh=5.0, zero_exchange_active=False
                ),
                "load": DeviceSetpoint(kw=-load_kw, type="static_load"),
            },
        )
        for t in range(len(forecast))
    ]
    result = _result(naive_cost=1.00, optimised_cost=0.97).model_copy(update={"schedule": schedule})
    return result, bundle, config


def test_idle_hybrid_inverter_delivers_what_its_panels_give() -> None:
    """The forecast is clipped to 0 and the 4 kW peak, and loses 10 % in the inverter."""
    out = apply_gain_threshold(*_hybrid_case([2.0, 0.0, -0.1, 6.0]))

    assert out.dispatch_suppressed
    assert [s.devices["hi"].kw for s in out.schedule] == pytest.approx([1.8, 0.0, 0.0, 3.6])
    # The house uses 3 kW; the grid covers the rest or takes the surplus.
    assert [s.grid_import_kw for s in out.schedule] == pytest.approx([1.2, 3.0, 3.0, 0.0])
    assert [s.grid_export_kw for s in out.schedule] == pytest.approx([0.0, 0.0, 0.0, 0.6])


def test_idle_hybrid_inverter_keeps_its_other_fields() -> None:
    result, bundle, config = _hybrid_case([2.0])

    setpoint = apply_gain_threshold(result, bundle, config).schedule[0].devices["hi"]

    assert (setpoint.type, setpoint.zero_exchange_active) == ("hybrid_inverter", False)


def test_an_idle_battery_keeps_its_measured_charge() -> None:
    """At 0 kW nothing enters or leaves the cells, so the measured 5 kWh stays."""
    out = apply_gain_threshold(_result(naive_cost=1.00, optimised_cost=0.97), _bundle(), _make_config(0.10))

    assert [s.devices["bat"].soc_kwh for s in out.schedule] == [5.0] * 4
    # Devices that store nothing have no charge.
    assert {s.devices[name].soc_kwh for s in out.schedule for name in ("pv", "load")} == {None}


def test_an_idle_hybrid_inverter_keeps_its_measured_charge_while_the_sun_shines() -> None:
    """All that the panels give goes to the house, so nothing is left for the battery.

    Above the peak of 4 kW the panels give 4 kW: the rest of the forecast does not
    exist and cannot charge the battery either. The plan ends its steps at 5 kWh.
    """
    out = apply_gain_threshold(*_hybrid_case([2.0, 0.0, -0.1, 6.0], soc_kwh=6.0))

    assert [s.devices["hi"].soc_kwh for s in out.schedule] == [6.0] * 4


@pytest.mark.parametrize(("available", "charge"), [(True, 12.0), (False, None)])
def test_an_idle_car_has_its_measured_charge_only_if_it_is_plugged_in(
    available: bool, charge: float | None
) -> None:
    config = _make_config(threshold=0.10).model_copy(
        update={"ev_chargers": {"car": EvConfig(capacity_kwh=50.0, charge_segments=[_seg()])}}
    )
    result = _result(naive_cost=1.00, optimised_cost=0.97)
    planned = DeviceSetpoint(kw=0.0, type="ev_charger", soc_kwh=20.0 if available else None)
    schedule = [
        s.model_copy(update={"devices": {**s.devices, "car": planned}}) for s in result.schedule
    ]
    inputs = _bundle(ev_inputs={"car": EvInputs(soc_kwh=12.0, available=available)})

    out = apply_gain_threshold(result.model_copy(update={"schedule": schedule}), inputs, config)

    assert out.dispatch_suppressed
    assert [s.devices["car"].soc_kwh for s in out.schedule] == [charge] * 4


@pytest.mark.parametrize(("export_limit_kw", "idles"), [(2.6, True), (2.5, False)])
def test_the_panels_of_a_hybrid_inverter_count_for_the_export_limit(
    export_limit_kw: float, idles: bool
) -> None:
    """With a house of 1 kW the panels export 2.6 kW, which the solved schedule avoids."""
    result, bundle, config = _hybrid_case([2.0, 4.0], load_kw=1.0)
    grid = config.grid.model_copy(update={"export_limit_kw": export_limit_kw})

    out = apply_gain_threshold(result, bundle, config.model_copy(update={"grid": grid}))

    assert out.dispatch_suppressed is idles
    if not idles:
        assert out is result


def test_the_panels_of_a_hybrid_inverter_count_for_the_import_limit() -> None:
    """A house of 3 kW with 1.8 kW from the panels takes 1.2 kW, so a limit of 2 kW allows idling."""
    result, bundle, config = _hybrid_case([2.0])
    grid = config.grid.model_copy(update={"import_limit_kw": 2.0})

    out = apply_gain_threshold(result, bundle, config.model_copy(update={"grid": grid}))

    assert out.dispatch_suppressed


# ---------------------------------------------------------------------------
# Grid limits: an idle schedule that breaks one is not published
# ---------------------------------------------------------------------------


def _limited(idle_kw: float, section: str, limits: dict[str, float]) -> tuple[SolveResult, MimirheimConfig]:
    """A small gain, and a battery that keeps the last step off the grid.

    ``idle_kw`` is the grid power of that step when the battery is idle:
    positive is import, negative is export. In the other steps it is zero.
    """
    config = _make_config(threshold=0.10)
    section_config = getattr(config, section).model_copy(update=limits)
    quiet = ScheduleStep(t=0, grid_import_kw=0.0, grid_export_kw=0.0, devices={})
    busy = ScheduleStep(
        t=3,
        grid_import_kw=0.0,
        grid_export_kw=0.0,
        devices={
            "bat": DeviceSetpoint(kw=idle_kw, type="battery"),
            "rest": DeviceSetpoint(kw=-idle_kw, type="static_load" if idle_kw > 0 else "pv"),
        },
    )
    steps = [quiet.model_copy(update={"t": t}) for t in range(3)] + [busy]
    result = _result(naive_cost=1.00, optimised_cost=0.97).model_copy(update={"schedule": steps})
    return result, config.model_copy(update={section: section_config})


_LIMITS = [
    pytest.param("grid", "import_limit_kw", 1.0, id="connection-import"),
    pytest.param("grid", "export_limit_kw", -1.0, id="connection-export"),
    pytest.param("constraints", "max_import_kw", 1.0, id="cap-import"),
    pytest.param("constraints", "max_export_kw", -1.0, id="cap-export"),
]


@pytest.mark.parametrize(("section", "field", "sign"), _LIMITS)
def test_no_suppression_when_idling_breaks_a_grid_limit(
    section: str, field: str, sign: float, caplog: pytest.LogCaptureFixture
) -> None:
    """The solved schedule is published, and the log says which limit and why."""
    result, config = _limited(sign * 2.5, section, {field: 2.0})

    with caplog.at_level(logging.INFO, logger="mimirheim.post_process"):
        out = apply_gain_threshold(result, _bundle(), config)

    assert out is result
    (message,) = [record.getMessage() for record in caplog.records]
    assert f"{section}.{field}" in message
    assert "step 3" in message
    assert "2.5000 kW" in message
    assert "2.0000 kW" in message


@pytest.mark.parametrize(("section", "field", "sign"), _LIMITS)
def test_suppression_when_idling_stays_at_the_grid_limit(section: str, field: str, sign: float) -> None:
    """A limit is a maximum, so an idle schedule that reaches it is allowed."""
    result, config = _limited(sign * 2.0, section, {field: 2.0})

    out = apply_gain_threshold(result, _bundle(), config)

    assert out.dispatch_suppressed


def test_there_is_no_cost_of_idling_when_idling_breaks_a_grid_limit() -> None:
    """Also when the plan gains enough, and then nothing needs to be logged."""
    result, config = _limited(2.5, "grid", {"import_limit_kw": 2.0})
    result = result.model_copy(update={"optimised_cost_eur": -1.0})

    assert apply_gain_threshold(result, _bundle(), config).idle_cost_eur is None


def test_rounded_setpoints_do_not_block_suppression() -> None:
    """Setpoints are rounded to 0.0001 kW, so a balanced step can seem to export that much."""
    result, config = _limited(-0.00009, "grid", {"export_limit_kw": 0.0})

    assert apply_gain_threshold(result, _bundle(), config).dispatch_suppressed
