"""Tests for the reported stored grid energy tax refund.

Covers the reference-rule pass over planned flows, its use in
``build_and_solve`` (``SolveResult.stored_energy`` and ``optimised_cost_eur``),
suppression, the MQTT payloads and the debug dumps, with the feature on and off.
"""

import json
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from mimirheim.config.schema import MimirheimConfig
from mimirheim.core.bundle import (
    BatteryInputs,
    DeviceSetpoint,
    ScheduleStep,
    SolveBundle,
    SolveResult,
    StoredEnergyAccounting,
)
from mimirheim.core.model_builder import build_and_solve, debug_dump
from mimirheim.core.post_process import apply_gain_threshold
from mimirheim.core.stored_energy import BatteryFlows, efficiency_minima, reference_accounting
from mimirheim.io.mqtt_publisher import MqttPublisher

# --- reference_accounting -------------------------------------------------------


def _flows(
    pool0: float,
    charge: list[float],
    discharge: list[float],
    soc_after: list[float],
    eta_c: float = 1.0,
    eta_d: float = 1.0,
) -> BatteryFlows:
    return BatteryFlows(
        pool0_kwh=pool0,
        charge_kwh=charge,
        discharge_kwh=discharge,
        soc_after_kwh=soc_after,
        eta_charge_min=eta_c,
        eta_discharge_min=eta_d,
    )


def test_review_counterexample_refund_is_deterministic() -> None:
    # Pool 1 kWh, SOC 2 -> 1, 4 kW for one quarter (1 kWh) exported. The
    # refund depends only on the planned flows, not on any solver attribution.
    acc = reference_accounting(
        rate_eur_per_kwh=0.1,
        import_kwh=[0.0],
        export_kwh=[1.0],
        batteries={"home": _flows(1.0, [0.0], [1.0], [1.0])},
    )
    assert acc.eligible_export_kwh == {"home": [pytest.approx(1.0)]}
    assert acc.pool_kwh == {"home": [pytest.approx(0.0)]}
    assert acc.refund_eur_per_step == [pytest.approx(0.1)]
    assert acc.refund_eur == pytest.approx(0.1)
    assert acc.rate_eur_per_kwh == 0.1


def test_house_use_drains_pool_before_export() -> None:
    # 1 kWh discharged, only 0.5 kWh reaches the grid: the other 0.5 kWh is
    # house use and drains the 0.6 kWh pool first, leaving 0.1 kWh eligible.
    acc = reference_accounting(
        rate_eur_per_kwh=0.1,
        import_kwh=[0.0],
        export_kwh=[0.5],
        batteries={"home": _flows(0.6, [0.0], [1.0], [4.0])},
    )
    assert acc.eligible_export_kwh["home"] == [pytest.approx(0.1)]
    assert acc.refund_eur == pytest.approx(0.01)


def test_import_and_pv_charge_split_over_two_batteries() -> None:
    # 1 kWh import + 1 kWh PV charge two batteries 1 kWh each; only the 1 kWh
    # import is grid-origin, split evenly.
    acc = reference_accounting(
        rate_eur_per_kwh=0.1,
        import_kwh=[1.0],
        export_kwh=[0.0],
        batteries={
            "a": _flows(0.0, [1.0], [0.0], [1.0]),
            "b": _flows(0.0, [1.0], [0.0], [1.0]),
        },
    )
    assert acc.pool_kwh["a"] == [pytest.approx(0.5)]
    assert acc.pool_kwh["b"] == [pytest.approx(0.5)]
    assert acc.refund_eur == 0.0


def test_charge_then_export_across_steps() -> None:
    # Step 0: 1 kWh grid charge at 0.9 -> pool 0.9. Step 1: 1 kWh exported,
    # 0.9 x 0.95 = 0.855 kWh eligible.
    acc = reference_accounting(
        rate_eur_per_kwh=0.1,
        import_kwh=[1.0, 0.0],
        export_kwh=[0.0, 1.0],
        batteries={"home": _flows(0.0, [1.0, 0.0], [0.0, 1.0], [0.9, 0.0], 0.9, 0.95)},
    )
    assert acc.eligible_export_kwh["home"] == [0.0, pytest.approx(0.855)]
    assert acc.refund_eur_per_step == [0.0, pytest.approx(0.0855)]
    assert acc.refund_eur == pytest.approx(sum(acc.refund_eur_per_step))


def test_accounting_model_forbids_extra_fields() -> None:
    with pytest.raises(ValueError):
        StoredEnergyAccounting.model_validate(
            {
                "rate_eur_per_kwh": 0.1,
                "refund_eur": 0.0,
                "refund_eur_per_step": [],
                "pool_kwh": {},
                "eligible_export_kwh": {},
                "extra": 1,
            }
        )


# --- build_and_solve ----------------------------------------------------------------


def _config(enabled: bool, threshold: float = 0.0) -> MimirheimConfig:
    grid: dict = {"import_limit_kw": 20.0, "export_limit_kw": 20.0}
    battery: dict = {
        "capacity_kwh": 10.0,
        "charge_segments": [{"power_max_kw": 4.0, "efficiency": 1.0}],
        "discharge_segments": [{"power_max_kw": 4.0, "efficiency": 1.0}],
    }
    if enabled:
        grid["stored_energy_tax_refund_eur_per_kwh"] = 0.10
        battery["stored_energy_tax_refund"] = True
    return MimirheimConfig.model_validate(
        {
            "mqtt": {"host": "localhost"},
            "grid": grid,
            "batteries": {"home": battery},
            "static_loads": {"base": {}},
            "objectives": {"min_dispatch_gain_eur": threshold},
        }
    )


def _bundle(enabled: bool) -> SolveBundle:
    return SolveBundle(
        strategy="minimize_cost",
        solve_time_utc=datetime(2027, 1, 5, 12, tzinfo=UTC),
        horizon_prices=[0.20] * 4,
        horizon_export_prices=[0.15] * 4,
        horizon_confidence=[1.0] * 4,
        pv_forecast=[0.0] * 4,
        base_load_forecast=[0.0] * 4,
        static_load_forecasts={"base": [0.0] * 4},
        battery_inputs={
            "home": BatteryInputs(soc_kwh=2.0, grid_origin_kwh=2.0 if enabled else None)
        },
    )


def _raw_cash(result: SolveResult, bundle: SolveBundle) -> float:
    return sum(
        (s.grid_import_kw * bundle.horizon_prices[s.t] - s.grid_export_kw * bundle.horizon_export_prices[s.t])
        * 0.25
        for s in result.schedule
    )


def _assert_matches_schedule(
    result: SolveResult, bundle: SolveBundle, config: MimirheimConfig
) -> None:
    """Recompute the refund from the published schedule and compare exactly.

    Flows come from each battery's net setpoint (positive is discharge) and
    its SOC, not from the solver, so an over- or under-credit in the
    extraction shows up here.
    """
    dt = 0.25
    flows: dict[str, BatteryFlows] = {}
    for name, cfg in config.batteries.items():
        if not cfg.stored_energy_tax_refund:
            continue
        inputs = bundle.battery_inputs[name]
        kw = [step.devices[name].kw for step in result.schedule]
        eta_c, eta_d = efficiency_minima(cfg)
        flows[name] = BatteryFlows(
            pool0_kwh=min(inputs.grid_origin_kwh or 0.0, inputs.soc_kwh),
            charge_kwh=[max(0.0, -v) * dt for v in kw],
            discharge_kwh=[max(0.0, v) * dt for v in kw],
            soc_after_kwh=[step.devices[name].soc_kwh or 0.0 for step in result.schedule],
            eta_charge_min=eta_c,
            eta_discharge_min=eta_d,
        )
    expected = reference_accounting(
        config.grid.stored_energy_tax_refund_eur_per_kwh,
        [step.grid_import_kw * dt for step in result.schedule],
        [step.grid_export_kw * dt for step in result.schedule],
        flows,
    )
    acc = result.stored_energy
    assert acc is not None
    assert set(acc.pool_kwh) == set(flows)
    assert acc.refund_eur == pytest.approx(expected.refund_eur, abs=1e-6)
    assert acc.refund_eur_per_step == pytest.approx(expected.refund_eur_per_step, abs=1e-6)
    for name in flows:
        assert acc.pool_kwh[name] == pytest.approx(expected.pool_kwh[name], abs=1e-6)
        assert acc.eligible_export_kwh[name] == pytest.approx(
            expected.eligible_export_kwh[name], abs=1e-6
        )
        socs = flows[name].soc_after_kwh
        assert all(p <= soc + 1e-6 for p, soc in zip(acc.pool_kwh[name], socs, strict=True))


def _solve_with(batteries: dict, inputs: dict[str, BatteryInputs]) -> tuple[SolveResult, SolveBundle, MimirheimConfig]:
    config = MimirheimConfig.model_validate(
        {
            "mqtt": {"host": "localhost"},
            "grid": {
                "import_limit_kw": 20.0,
                "export_limit_kw": 20.0,
                "stored_energy_tax_refund_eur_per_kwh": 0.10,
            },
            "batteries": batteries,
            "static_loads": {"base": {}},
        }
    )
    bundle = SolveBundle(
        strategy="minimize_cost",
        solve_time_utc=datetime(2027, 1, 5, 12, tzinfo=UTC),
        horizon_prices=[0.10, 0.10, 0.30, 0.30, 0.10, 0.30],
        horizon_export_prices=[0.05, 0.05, 0.25, 0.25, 0.05, 0.25],
        horizon_confidence=[1.0] * 6,
        pv_forecast=[0.0] * 6,
        base_load_forecast=[0.5, 0.5, 1.0, 1.0, 0.5, 1.0],
        static_load_forecasts={"base": [0.5, 0.5, 1.0, 1.0, 0.5, 1.0]},
        battery_inputs=inputs,
    )
    return build_and_solve(bundle, config), bundle, config


_MIXED_SEGMENTS = {
    "capacity_kwh": 10.0,
    "charge_segments": [
        {"power_max_kw": 2.0, "efficiency": 0.98},
        {"power_max_kw": 2.0, "efficiency": 0.9},
    ],
    "discharge_segments": [
        {"power_max_kw": 2.0, "efficiency": 0.97},
        {"power_max_kw": 2.0, "efficiency": 0.85},
    ],
}


def test_sos2_battery_accounting_matches_schedule() -> None:
    battery = {
        "capacity_kwh": 10.0,
        "stored_energy_tax_refund": True,
        "charge_efficiency_curve": [
            {"power_kw": 0.0, "efficiency": 0.5},
            {"power_kw": 2.0, "efficiency": 0.96},
            {"power_kw": 4.0, "efficiency": 0.92},
        ],
        "discharge_efficiency_curve": [
            {"power_kw": 0.0, "efficiency": 0.5},
            {"power_kw": 4.0, "efficiency": 0.93},
        ],
    }
    result, bundle, config = _solve_with(
        {"home": battery}, {"home": BatteryInputs(soc_kwh=3.0, grid_origin_kwh=1.0)}
    )
    assert result.solve_status in ("optimal", "feasible")
    _assert_matches_schedule(result, bundle, config)


def test_mixed_flagged_and_unflagged_batteries() -> None:
    result, bundle, config = _solve_with(
        {
            "flagged": {**_MIXED_SEGMENTS, "stored_energy_tax_refund": True},
            "plain": dict(_MIXED_SEGMENTS),
        },
        {
            "flagged": BatteryInputs(soc_kwh=3.0, grid_origin_kwh=2.0),
            "plain": BatteryInputs(soc_kwh=3.0),
        },
    )
    assert result.solve_status in ("optimal", "feasible")
    assert result.stored_energy is not None
    assert set(result.stored_energy.pool_kwh) == {"flagged"}
    _assert_matches_schedule(result, bundle, config)


def test_oversized_pool_accounting_starts_at_soc() -> None:
    result, bundle, config = _solve_with(
        {"home": {**_MIXED_SEGMENTS, "stored_energy_tax_refund": True}},
        {"home": BatteryInputs(soc_kwh=1.0, grid_origin_kwh=10.0)},
    )
    assert result.solve_status in ("optimal", "feasible")
    _assert_matches_schedule(result, bundle, config)
    acc = result.stored_energy
    assert acc is not None
    # Never more eligible export than the 1 kWh pool plus grid-attributed charge.
    eta_c, _ = efficiency_minima(config.batteries["home"])
    grid_charge = sum(
        max(0.0, -s.devices["home"].kw) * 0.25 for s in result.schedule
    )
    assert sum(acc.eligible_export_kwh["home"]) <= 1.0 + grid_charge * eta_c + 1e-6


def test_tiny_negative_solver_residuals_are_ignored() -> None:
    acc = reference_accounting(
        rate_eur_per_kwh=0.1,
        import_kwh=[-1e-12, 0.0],
        export_kwh=[0.0, -1e-12],
        batteries={"home": _flows(0.5, [-1e-12, 0.0], [0.0, -1e-12], [0.5, -1e-12])},
    )
    assert acc.refund_eur == 0.0
    assert acc.eligible_export_kwh["home"] == [0.0, 0.0]
    assert acc.pool_kwh["home"] == [pytest.approx(0.5), 0.0]
    assert all(p >= 0.0 for p in acc.pool_kwh["home"])


def test_feature_off_has_no_accounting() -> None:
    bundle = _bundle(enabled=False)
    result = build_and_solve(bundle, _config(enabled=False))
    assert result.stored_energy is None
    assert result.optimised_cost_eur == pytest.approx(_raw_cash(result, bundle), abs=1e-9)


def test_feature_on_reports_reference_refund() -> None:
    bundle = _bundle(enabled=True)
    result = build_and_solve(bundle, _config(enabled=True))
    acc = result.stored_energy
    assert acc is not None
    assert acc.rate_eur_per_kwh == 0.10
    assert len(acc.refund_eur_per_step) == 4
    assert len(acc.pool_kwh["home"]) == 4
    assert len(acc.eligible_export_kwh["home"]) == 4
    for t in range(4):
        assert acc.refund_eur_per_step[t] == pytest.approx(
            0.10 * acc.eligible_export_kwh["home"][t]
        )
    assert acc.refund_eur == pytest.approx(sum(acc.refund_eur_per_step))
    # The 2 kWh starting pool is exported with no house load: all eligible.
    assert acc.refund_eur >= 0.10 * 2.0 - 1e-6
    _assert_matches_schedule(result, bundle, _config(enabled=True))
    # The refund lowers the bill.
    assert result.optimised_cost_eur == pytest.approx(
        _raw_cash(result, bundle) - acc.refund_eur, abs=1e-9
    )


def test_refund_counts_toward_dispatch_gain() -> None:
    # Naive cost is 0 (no load, no PV). The raw cash flow alone already shows a
    # gain; the refund adds at least 0.2 EUR, so a threshold between the raw
    # gain and the refund-inclusive gain keeps dispatch.
    bundle = _bundle(enabled=True)
    result = build_and_solve(bundle, _config(enabled=True))
    assert result.stored_energy is not None
    raw_gain = result.naive_cost_eur - _raw_cash(result, bundle)
    full_gain = result.naive_cost_eur - result.optimised_cost_eur
    threshold = (raw_gain + full_gain) / 2.0
    kept = apply_gain_threshold(result, bundle, _config(enabled=True, threshold=threshold))
    assert kept.dispatch_suppressed is False
    assert kept.stored_energy is not None


def test_suppression_clears_accounting() -> None:
    bundle = _bundle(enabled=True)
    result = build_and_solve(bundle, _config(enabled=True))
    suppressed = apply_gain_threshold(result, bundle, _config(enabled=True, threshold=100.0))
    assert suppressed.dispatch_suppressed is True
    assert suppressed.stored_energy is None
    # optimised_cost_eur keeps the original solution's value, refund included.
    assert suppressed.optimised_cost_eur == result.optimised_cost_eur


# --- MQTT payloads ------------------------------------------------------------------


def _result_with(acc: StoredEnergyAccounting | None) -> SolveResult:
    step = ScheduleStep(
        t=0,
        grid_import_kw=0.0,
        grid_export_kw=1.0,
        devices={"home": DeviceSetpoint(kw=1.0, type="battery", soc_kwh=1.0)},
    )
    return SolveResult(
        strategy="minimize_cost",
        solve_time_utc=datetime(2027, 1, 5, 12, tzinfo=UTC),
        objective_value=0.0,
        solve_status="optimal",
        schedule=[step],
        stored_energy=acc,
    )


_ACC = StoredEnergyAccounting(
    rate_eur_per_kwh=0.1,
    refund_eur=0.123456,
    refund_eur_per_step=[0.123456],
    pool_kwh={"home": [0.0]},
    eligible_export_kwh={"home": [1.23456]},
)


def _published(result: SolveResult, enabled: bool) -> dict[str, str]:
    client = MagicMock()
    publisher = MqttPublisher(client=client, config=_config(enabled=enabled))
    publisher.publish_result(result)
    publisher.publish_last_solve_status(result=result, error=None)
    return {c.args[0]: c.args[1] for c in client.publish.call_args_list}


@pytest.mark.parametrize("acc", [None, _ACC])
def test_schedule_and_current_payloads_never_carry_accounting(
    acc: StoredEnergyAccounting | None,
) -> None:
    config = _config(enabled=acc is not None)
    payloads = _published(_result_with(acc), enabled=acc is not None)
    assert "stored_energy" not in json.loads(payloads[config.outputs.schedule])
    assert "stored_energy" not in json.loads(payloads[config.outputs.current])


def test_summary_carries_refund_only_when_enabled() -> None:
    config = _config(enabled=True)
    on = json.loads(_published(_result_with(_ACC), enabled=True)[config.outputs.last_solve])
    assert on["stored_energy_refund_eur"] == 0.1235
    off = json.loads(_published(_result_with(None), enabled=False)[config.outputs.last_solve])
    assert "stored_energy_refund_eur" not in off


# --- debug dumps ----------------------------------------------------------------------


def _dumps(tmp_path: Path, enabled: bool) -> tuple[dict, dict]:
    bundle = _bundle(enabled=enabled)
    config = _config(enabled=enabled)
    result = build_and_solve(bundle, config)
    paths = debug_dump(bundle, result, config, tmp_path, max_dumps=5)
    assert paths is not None
    return json.loads(paths[0].read_text()), json.loads(paths[1].read_text())


def test_feature_off_dumps_have_no_new_keys(tmp_path: Path) -> None:
    inp, out = _dumps(tmp_path, enabled=False)
    assert "stored_energy_tax_refund_eur_per_kwh" not in inp["config"]["grid"]
    battery = inp["config"]["batteries"]["home"]
    assert "stored_energy_tax_refund" not in battery
    assert "grid_origin_energy" not in battery.get("inputs", {})
    assert "grid_origin_kwh" not in inp["battery_inputs"]["home"]
    assert "stored_energy" not in out


def test_feature_on_dumps_carry_settings_and_accounting(tmp_path: Path) -> None:
    inp, out = _dumps(tmp_path, enabled=True)
    assert inp["config"]["grid"]["stored_energy_tax_refund_eur_per_kwh"] == 0.10
    battery = inp["config"]["batteries"]["home"]
    assert battery["stored_energy_tax_refund"] is True
    assert battery["inputs"]["grid_origin_energy"] == "mimir/input/battery/home/grid_origin_kwh"
    assert inp["battery_inputs"]["home"]["grid_origin_kwh"] == 2.0
    assert out["stored_energy"]["refund_eur"] > 0.0
