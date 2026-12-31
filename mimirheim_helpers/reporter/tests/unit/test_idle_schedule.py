"""Unit tests: a report about an idle schedule, as mimirheim itself writes it.

The dump comes from the code of mimirheim, not from a hand-written dictionary.
So these tests also fail when mimirheim stops publishing what the reporter needs.
"""

import json
import logging
import re
from pathlib import Path
from typing import Any

import pytest

from mimirheim.config.schema import MimirheimConfig
from mimirheim.core.bundle import SolveBundle
from mimirheim.core.model_builder import build_and_solve, debug_dump
from mimirheim.core.post_process import apply_gain_threshold
from reporter.household import build_household_html
from reporter.metrics import compute_schedule_metrics, hybrid_splits
from reporter.render import build_report_html

_SEGMENTS = [{"power_max_kw": 3.0, "efficiency": 0.95}]


@pytest.fixture
def idle_dump(tmp_path: Path) -> tuple[dict[str, Any], dict[str, Any]]:
    """An hour with a house of 3 kW, 2 kW of sun behind a hybrid inverter, and storage at rest.

    The price does not change, so nothing is gained by using the storage.
    """
    config = MimirheimConfig.model_validate(
        {
            "mqtt": {"host": "localhost", "client_id": "test"},
            "grid": {"import_limit_kw": 10.0, "export_limit_kw": 10.0},
            "objectives": {"min_dispatch_gain_eur": 1.0},
            "static_loads": {"house": {}},
            "batteries": {
                "bat": {
                    "capacity_kwh": 10.0,
                    "charge_segments": _SEGMENTS,
                    "discharge_segments": _SEGMENTS,
                }
            },
            "ev_chargers": {
                "car": {
                    "capacity_kwh": 50.0,
                    "charge_segments": _SEGMENTS,
                    "discharge_segments": _SEGMENTS,
                }
            },
            "hybrid_inverters": {
                "hyb": {
                    "capacity_kwh": 10.0,
                    "max_charge_kw": 3.0,
                    "max_discharge_kw": 3.0,
                    "max_pv_kw": 4.0,
                    "inverter_efficiency": 0.9,
                }
            },
        }
    )
    bundle = SolveBundle.model_validate(
        {
            "solve_time_utc": "2026-06-01T12:00:00Z",
            "horizon_prices": [0.30] * 4,
            "horizon_export_prices": [0.05] * 4,
            "horizon_confidence": [1.0] * 4,
            "base_load_forecast": [3.0] * 4,
            "pv_forecast": [0.0] * 4,
            "battery_inputs": {"bat": {"soc_kwh": 5.0}},
            "ev_inputs": {"car": {"soc_kwh": 20.0, "available": True}},
            "hybrid_inverter_inputs": {"hyb": {"soc_kwh": 6.0, "pv_forecast_kw": [2.0] * 4}},
        }
    )
    solved = build_and_solve(bundle, config).model_copy(
        # A gain of zero, whatever plan the solver chose.
        update={"naive_cost_eur": 0.0, "optimised_cost_eur": 0.0, "soc_credit_eur": 0.0}
    )
    idle = apply_gain_threshold(solved, bundle, config)
    assert idle.dispatch_suppressed
    debug_dump(bundle, idle, config, tmp_path, max_dumps=0)
    [inp], [out] = (list(tmp_path.glob(f"*_{kind}.json")) for kind in ("input", "output"))
    return json.loads(inp.read_text()), json.loads(out.read_text())


def test_the_panels_of_an_idle_hybrid_inverter_are_sun_and_not_battery(
    idle_dump: tuple[dict[str, Any], dict[str, Any]],
) -> None:
    """The panels give 2 kW, of which 1.8 kW reaches the house. The battery gives nothing."""
    inp, out = idle_dump
    for step in hybrid_splits(out["schedule"], inp):
        assert step["hyb"].battery_ac_kw == 0.0
        assert step["hyb"].pv_ac_kw == pytest.approx(1.8)
        assert step["hyb"].pv_dc_kw == pytest.approx(2.0)
        assert step["hyb"].pv_to_cell_kw == 0.0
    assert compute_schedule_metrics(out["schedule"], inp).pv_total_kwh == pytest.approx(2.0)

    page = re.search(
        r'<script id="household-data" type="application/json">(.*?)</script>',
        build_household_html(inp, out),
        re.DOTALL,
    )
    assert page is not None
    data = json.loads(page.group(1).replace("<\\/", "</"))
    assert data["sun_home"] == pytest.approx([1.8] * 4)
    assert data["batt_home"] == pytest.approx([0.0] * 4)


def test_a_report_about_an_idle_schedule_misses_no_charge(
    idle_dump: tuple[dict[str, Any], dict[str, Any]], caplog: pytest.LogCaptureFixture
) -> None:
    inp, out = idle_dump
    with caplog.at_level(logging.WARNING):
        build_report_html(inp, out)
    assert "missing soc_kwh" not in caplog.text
    charges = {
        name: [step["devices"][name]["soc_kwh"] for step in out["schedule"]]
        for name in ("bat", "car", "hyb")
    }
    assert charges == {"bat": [5.0] * 4, "car": [20.0] * 4, "hyb": [6.0] * 4}


def test_the_report_shows_the_gain_that_mimirheim_compared(
    idle_dump: tuple[dict[str, Any], dict[str, Any]],
) -> None:
    """Idling imports 1.2 kW for an hour at 0.30 EUR/kWh, and the plan in the dump costs nothing."""
    page = build_report_html(*idle_dump)
    for label in ("Cost of idling", "Gain vs idling"):
        assert re.search(rf'{label}</td><td class="val">0\.3600 €</td>', page), label
