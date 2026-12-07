"""Tests for the stored grid energy tax refund configuration.

Covers the grid-level refund rate, the per-battery eligibility flag, the
battery-only grid-origin input topic and the validators that tie them together.
Hybrid inverters must not accept the grid-origin input.
"""

import math

import pytest
from pydantic import ValidationError

from mimirheim.config.schema import (
    BatteryConfig,
    GridConfig,
    HybridInverterConfig,
    MimirheimConfig,
)


def _battery(**overrides: object) -> dict:
    base: dict = {
        "capacity_kwh": 10.0,
        "charge_segments": [{"power_max_kw": 5.0, "efficiency": 0.95}],
        "discharge_segments": [{"power_max_kw": 5.0, "efficiency": 0.95}],
    }
    base.update(overrides)
    return base


def _config(rate: float | None = None, **battery_overrides: object) -> dict:
    grid: dict = {"import_limit_kw": 25.0, "export_limit_kw": 25.0}
    if rate is not None:
        grid["stored_energy_tax_refund_eur_per_kwh"] = rate
    return {
        "grid": grid,
        "mqtt": {"host": "localhost"},
        "batteries": {"home": _battery(**battery_overrides)},
    }


def test_rate_defaults_to_zero() -> None:
    grid = GridConfig(import_limit_kw=10.0, export_limit_kw=10.0)
    assert grid.stored_energy_tax_refund_eur_per_kwh == 0.0


@pytest.mark.parametrize("bad", [-0.01, math.nan, math.inf])
def test_rate_rejects_negative_and_non_finite(bad: float) -> None:
    with pytest.raises(ValidationError):
        GridConfig(
            import_limit_kw=10.0,
            export_limit_kw=10.0,
            stored_energy_tax_refund_eur_per_kwh=bad,
        )


def test_battery_flag_defaults_to_false() -> None:
    cfg = BatteryConfig.model_validate(_battery())
    assert cfg.stored_energy_tax_refund is False


def test_enabled_config_derives_grid_origin_topic() -> None:
    cfg = MimirheimConfig.model_validate(
        _config(rate=0.1065, stored_energy_tax_refund=True)
    )
    inputs = cfg.batteries["home"].inputs
    assert inputs is not None
    assert inputs.grid_origin_energy == "mimir/input/battery/home/grid_origin_kwh"


def test_explicit_grid_origin_topic_is_kept() -> None:
    cfg = MimirheimConfig.model_validate(
        _config(
            rate=0.1065,
            stored_energy_tax_refund=True,
            inputs={"grid_origin_energy": "custom/pool"},
        )
    )
    inputs = cfg.batteries["home"].inputs
    assert inputs is not None
    assert inputs.grid_origin_energy == "custom/pool"


def test_disabled_config_leaves_grid_origin_topic_unset() -> None:
    cfg = MimirheimConfig.model_validate(_config())
    inputs = cfg.batteries["home"].inputs
    assert inputs is not None
    assert inputs.grid_origin_energy is None


def test_flag_without_rate_rejected() -> None:
    with pytest.raises(ValidationError, match="stored_energy_tax_refund_eur_per_kwh"):
        MimirheimConfig.model_validate(_config(stored_energy_tax_refund=True))


def test_rate_without_flagged_battery_rejected() -> None:
    with pytest.raises(ValidationError, match="stored_energy_tax_refund"):
        MimirheimConfig.model_validate(_config(rate=0.1065))


def test_rate_without_any_battery_rejected() -> None:
    raw = _config(rate=0.1065)
    raw["batteries"] = {}
    with pytest.raises(ValidationError, match="stored_energy_tax_refund"):
        MimirheimConfig.model_validate(raw)


def test_flag_with_inputs_null_rejected() -> None:
    with pytest.raises(ValidationError, match="inputs"):
        BatteryConfig.model_validate(_battery(stored_energy_tax_refund=True, inputs=None))


def test_hybrid_inverter_rejects_grid_origin_input() -> None:
    with pytest.raises(ValidationError):
        HybridInverterConfig.model_validate(
            {
                "capacity_kwh": 10.0,
                "min_soc_kwh": 1.0,
                "max_charge_kw": 5.0,
                "max_discharge_kw": 5.0,
                "max_pv_kw": 6.0,
                "inputs": {"grid_origin_energy": "x/y"},
            }
        )


def test_hybrid_inverter_has_no_refund_flag() -> None:
    with pytest.raises(ValidationError):
        HybridInverterConfig.model_validate(
            {
                "capacity_kwh": 10.0,
                "min_soc_kwh": 1.0,
                "max_charge_kw": 5.0,
                "max_discharge_kw": 5.0,
                "max_pv_kw": 6.0,
                "stored_energy_tax_refund": True,
            }
        )


def test_soc_only_inputs_instance_is_upgraded() -> None:
    from mimirheim.config.schema import BatteryInputsConfig, StorageBatteryInputsConfig

    cfg = BatteryConfig.model_validate(
        {**_battery(), "inputs": BatteryInputsConfig(soc={"topic": "a/b", "unit": "kwh"})}
    )
    assert isinstance(cfg.inputs, StorageBatteryInputsConfig)
    assert cfg.inputs.soc.topic == "a/b"
    assert cfg.inputs.soc.unit == "kwh"
    assert cfg.inputs.grid_origin_energy is None
