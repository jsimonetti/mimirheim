"""Behavioural checks for the stored_grid_energy_refund golden scenario.

The golden file locks the exact schedule; these tests state why it is right.
With the refund the battery charges in the cheap steps and exports in the
evening, and the reported refund replays exactly from the published schedule.
With the flag and the rate both removed (the validator requires them together)
the same prices never make an export worthwhile: the battery still charges to
hold energy for after the horizon, but sends nothing to the grid.
"""

import json
from pathlib import Path

import pytest
import yaml

from mimirheim.config.schema import MimirheimConfig
from mimirheim.core.bundle import SolveBundle, SolveResult
from mimirheim.core.model_builder import build_and_solve
from mimirheim.core.stored_energy import BatteryFlows, efficiency_minima, reference_accounting

_DIR = Path(__file__).parent / "stored_grid_energy_refund"
_CHEAP = range(0, 6)
_EVENING = range(10, 16)
_DT = 0.25


def _solve(enabled: bool) -> tuple[SolveResult, SolveBundle, MimirheimConfig]:
    config_data = yaml.safe_load((_DIR / "config.yaml").read_text())
    if not enabled:
        del config_data["grid"]["stored_energy_tax_refund_eur_per_kwh"]
        del config_data["batteries"]["bat"]["stored_energy_tax_refund"]
    bundle = SolveBundle.model_validate(json.loads((_DIR / "input.json").read_text()))
    config = MimirheimConfig.model_validate(config_data)
    result = build_and_solve(bundle, config)
    assert result.solve_status == "optimal"
    assert len(result.schedule) == len(bundle.horizon_prices)
    return result, bundle, config


def test_without_refund_the_battery_never_exports() -> None:
    """Without the refund no step exports, though the battery does work."""
    result, _, _ = _solve(enabled=False)
    assert result.stored_energy is None
    assert any(abs(step.devices["bat"].kw) > 1e-6 for step in result.schedule)
    assert all(step.grid_export_kw < 1e-6 for step in result.schedule)


def test_with_refund_the_battery_charges_cheap_and_exports_in_the_evening() -> None:
    """With the refund the battery charges only in the cheap steps, exports
    only in the evening, and the reported pool and eligible export replay
    exactly from the published schedule."""
    result, bundle, config = _solve(enabled=True)
    kw = [step.devices["bat"].kw for step in result.schedule]
    charged = [i for i, v in enumerate(kw) if v < -1e-6]
    exported = [i for i, s in enumerate(result.schedule) if s.grid_export_kw > 1e-6]
    assert charged and set(charged) <= set(_CHEAP)
    assert exported and set(exported) <= set(_EVENING)

    eta_c, eta_d = efficiency_minima(config.batteries["bat"])
    inputs = bundle.battery_inputs["bat"]
    expected = reference_accounting(
        config.grid.stored_energy_tax_refund_eur_per_kwh,
        [s.grid_import_kw * _DT for s in result.schedule],
        [s.grid_export_kw * _DT for s in result.schedule],
        {
            "bat": BatteryFlows(
                pool0_kwh=min(inputs.grid_origin_kwh or 0.0, inputs.soc_kwh),
                charge_kwh=[max(0.0, -v) * _DT for v in kw],
                discharge_kwh=[max(0.0, v) * _DT for v in kw],
                soc_after_kwh=[s.devices["bat"].soc_kwh or 0.0 for s in result.schedule],
                eta_charge_min=eta_c,
                eta_discharge_min=eta_d,
            )
        },
    )
    acc = result.stored_energy
    assert acc is not None
    assert acc.pool_kwh["bat"] == pytest.approx(expected.pool_kwh["bat"], abs=1e-6)
    assert acc.eligible_export_kwh["bat"] == pytest.approx(
        expected.eligible_export_kwh["bat"], abs=1e-6
    )
    assert acc.refund_eur_per_step == pytest.approx(expected.refund_eur_per_step, abs=1e-6)
    # With no house load every exported kWh came from the grid-origin pool.
    export_kwh = sum(s.grid_export_kw for s in result.schedule) * _DT
    assert sum(acc.eligible_export_kwh["bat"]) == pytest.approx(export_kwh, abs=1e-6)
