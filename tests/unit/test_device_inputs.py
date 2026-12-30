"""Each device takes its own inputs from the bundle, and a mismatch is an error.

The household of ``test_device_type_lists.py`` has a device of every type. The
cases with several solar arrays or static loads are in
``test_multi_pv_double_count.py`` and ``test_multi_static_load_double_count.py``.
"""

import pytest

from mimirheim.core.bundle import SolveBundle, SolveResult
from mimirheim.core.model_builder import build_and_solve
from mimirheim.devices.registry import DEVICE_CLASSES
from tests.unit.test_device_type_lists import configure

# Types whose device is allowed to have no inputs of its own, with the reason.
OPTIONAL = {
    "pv_arrays": "the total forecast is that of the only array",
    "static_loads": "the total forecast is that of the only load",
    "deferrable_loads": "a load without a window need not run",
}


def solve_without_inputs(section: str) -> SolveResult:
    bundle = SolveBundle.model_validate(
        {
            "solve_time_utc": "2026-01-01T00:00:00Z",
            "horizon_prices": [0.3, 0.3],
            "horizon_export_prices": [0.1, 0.1],
            "horizon_confidence": [1.0, 1.0],
            "pv_forecast": [2.0, 2.0],
            "base_load_forecast": [1.0, 1.0],
        }
    )
    return build_and_solve(bundle, configure({section: "device"}))


@pytest.mark.parametrize("section", [s for s in DEVICE_CLASSES if s not in OPTIONAL])
def test_a_device_without_inputs_is_an_error(section: str) -> None:
    with pytest.raises(ValueError, match="'device' .*has no entry in bundle"):
        solve_without_inputs(section)


@pytest.mark.parametrize(
    ("section", "power_kw", "naive_kw"),
    [("pv_arrays", 2.0, -1.0), ("static_loads", -1.0, -1.0), ("deferrable_loads", 0.0, -1.0)],
)
def test_a_device_that_may_do_without(section: str, power_kw: float, naive_kw: float) -> None:
    """The baseline counts each total once, also when no device has it."""
    result = solve_without_inputs(section)
    assert [step.devices["device"].kw for step in result.schedule] == [power_kw] * 2
    assert result.naive_cost_eur == pytest.approx(2 * 0.25 * naive_kw * 0.1)


@pytest.mark.parametrize(
    ("field", "section", "message"),
    [
        ("pv_forecasts", "static_loads", "unknown PV array"),
        ("static_load_forecasts", "pv_arrays", "unknown static load"),
    ],
)
def test_a_forecast_without_any_device_of_its_type_is_an_error(
    field: str, section: str, message: str
) -> None:
    series = [1.0, 1.0]
    bundle = SolveBundle.model_validate(
        {
            "solve_time_utc": "2026-01-01T00:00:00Z",
            "horizon_prices": [0.3, 0.3],
            "horizon_export_prices": [0.1, 0.1],
            "horizon_confidence": [1.0, 1.0],
            "pv_forecast": series,
            "base_load_forecast": series,
            field: {"removed": series},
        }
    )
    with pytest.raises(ValueError, match=message):
        build_and_solve(bundle, configure({section: "device"}))


def test_a_hybrid_inverter_accounts_for_the_solar_total() -> None:
    """Its panels replace the total in the baseline, as an array does."""
    bundle = SolveBundle.model_validate(
        {
            "solve_time_utc": "2026-01-01T00:00:00Z",
            "horizon_prices": [0.4, 0.4],
            "horizon_export_prices": [0.1, 0.1],
            "horizon_confidence": [1.0, 1.0],
            "pv_forecast": [9.0, 9.0],
            "base_load_forecast": [1.0, 1.0],
            "hybrid_inverter_inputs": {"device": {"soc_kwh": 5.0, "pv_forecast_kw": [0.0, 0.0]}},
        }
    )
    result = build_and_solve(bundle, configure({"hybrid_inverters": "device"}))
    assert result.naive_cost_eur == pytest.approx(2 * 0.25 * 1.0 * 0.4)
