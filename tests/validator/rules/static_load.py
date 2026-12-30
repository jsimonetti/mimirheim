"""Rule for static loads: SL-01."""

from collections.abc import Iterator

from tests.validator.engine import TOLERANCE, Case, Finding, rule
from tests.validator.forecasts import own_forecast


@rule("SL-01")
def load_equals_its_own_forecast(case: Case) -> Iterator[Finding]:
    """A static load cannot be moved or reduced, and does not draw what another load draws."""
    loads = case.config.static_loads
    for name in loads:
        forecast = own_forecast(
            name, case.bundle.static_load_forecasts, case.bundle.base_load_forecast, len(loads)
        )
        for t, setpoint in case.setpoints(name):
            if abs(-setpoint.kw - forecast[t]) > TOLERANCE:
                yield Finding(
                    f"draws {-setpoint.kw:.4f} kW, but its forecast is {forecast[t]:.4f} kW", t, name
                )
