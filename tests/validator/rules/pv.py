"""Rules for PV arrays: PV-01 to PV-03.

An array that mimirheim controls also gets a command: a power limit, or on or
off. What the array then does follows from the command and the sun, so the
rules check that this is the power that was planned.
"""

from collections.abc import Iterator

from mimirheim.config.schema import PvConfig
from mimirheim.core.bundle import DeviceSetpoint
from tests.validator.engine import TOLERANCE, Case, Finding, rule
from tests.validator.forecasts import own_forecast


def _steps(case: Case) -> Iterator[tuple[str, PvConfig, int, DeviceSetpoint, float]]:
    """Yield every step of every array, with the power it can give then.

    That is its forecast, but not less than zero, which is sensor noise, and not
    more than its peak power.
    """
    arrays = case.config.pv_arrays
    for name, config in arrays.items():
        forecast = own_forecast(
            name, case.bundle.pv_forecasts, case.bundle.pv_forecast, len(arrays)
        )
        for t, setpoint in case.setpoints(name):
            yield name, config, t, setpoint, min(config.max_power_kw, max(0.0, forecast[t]))


@rule("PV-01")
def output_within_the_forecast(case: Case) -> Iterator[Finding]:
    """Output lies between zero and the clipped forecast.

    An array that cannot be controlled gives exactly its forecast. One with a
    continuous power limit gives what that limit leaves.
    """
    for name, config, t, setpoint, available in _steps(case):
        kw = setpoint.kw
        if not -TOLERANCE <= kw <= available + TOLERANCE:
            yield Finding(f"gives {kw:.4f} kW, while 0 to {available:.4f} kW is possible", t, name)
        elif config.capabilities.power_limit:
            limit = setpoint.power_limit_kw
            if limit is None:
                yield Finding("has no power limit", t, name)
            elif abs(kw - min(available, limit)) > TOLERANCE:
                yield Finding(
                    f"gives {kw:.4f} kW with a limit of {limit:.4f} kW and {available:.4f} kW "
                    "available",
                    t,
                    name,
                )
        elif not config.capabilities.on_off and config.production_stages is None:
            if kw < available - TOLERANCE:
                yield Finding(
                    f"gives {kw:.4f} of {available:.4f} kW, but nothing can limit it", t, name
                )


@rule("PV-02")
def on_off_array_gives_all_or_nothing(case: Case) -> Iterator[Finding]:
    """An array that can only be switched gives its full forecast when on, and zero when off."""
    for name, config, t, setpoint, available in _steps(case):
        if not config.capabilities.on_off:
            continue
        if setpoint.on_off_active is None:
            yield Finding("is not told to be on or off", t, name)
            continue
        expected = available if setpoint.on_off_active else 0.0
        if abs(setpoint.kw - expected) > TOLERANCE:
            state = "on" if setpoint.on_off_active else "off"
            yield Finding(
                f"gives {setpoint.kw:.4f} kW, but {state} means {expected:.4f} kW", t, name
            )


@rule("PV-03")
def staged_array_gives_a_stage_or_its_forecast(case: Case) -> Iterator[Finding]:
    """The limit is one of the stages, and output is the lower of that and the forecast."""
    for name, config, t, setpoint, available in _steps(case):
        stages = config.production_stages
        if stages is None:
            continue
        limit = setpoint.power_limit_kw
        if limit is None:
            yield Finding("has no stage", t, name)
        elif all(abs(limit - stage) > TOLERANCE for stage in stages):
            yield Finding(f"is limited to {limit:.4f} kW, which is not one of {stages}", t, name)
        elif abs(setpoint.kw - min(available, limit)) > TOLERANCE:
            yield Finding(
                f"gives {setpoint.kw:.4f} kW in stage {limit} kW with {available:.4f} kW available",
                t,
                name,
            )
