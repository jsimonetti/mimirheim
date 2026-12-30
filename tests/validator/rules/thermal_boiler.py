"""Rules for thermal boilers: TB-01 to TB-03."""

from collections.abc import Iterator

from mimirheim.config.schema import ThermalBoilerConfig
from tests.validator.engine import Case, Finding, rule
from tests.validator.thermal import (
    off_or_rated,
    possible_power,
    short_runs,
    tank_findings,
    tank_is_full,
)


def _boilers(case: Case) -> Iterator[tuple[str, ThermalBoilerConfig, list[float]]]:
    """Yield name, configuration and drawn power per step of each boiler."""
    for name, config in case.config.thermal_boilers.items():
        if name in case.bundle.thermal_boiler_inputs:
            yield name, config, [-setpoint.kw for _, setpoint in case.setpoints(name)]


@rule("TB-01")
def boiler_is_off_or_at_rated_power(case: Case) -> Iterator[Finding]:
    """A boiler has no power between zero and its rated power."""
    for name, config, power in _boilers(case):
        yield from off_or_rated(name, power, config.elec_power_kw)


@rule("TB-02")
def boiler_tank_stays_in_range(case: Case) -> Iterator[Finding]:
    """The water stays between ``min_temp_c`` and ``setpoint_c``, or returns there."""
    for name, config, power in _boilers(case):
        start = case.bundle.thermal_boiler_inputs[name].current_temp_c
        possible = possible_power(case, power, config.elec_power_kw)
        yield from tank_findings(
            config,
            name,
            start,
            [kw * config.cop for kw in power],
            [kw * config.cop for kw in possible],
        )


@rule("TB-03")
def boiler_runs_for_its_minimum(case: Case) -> Iterator[Finding]:
    """A boiler that starts keeps running for ``min_run_steps``, or until its tank is full.

    The tank is full when one more step of heat would pass ``setpoint_c``.
    """
    for name, config, power in _boilers(case):
        start = case.bundle.thermal_boiler_inputs[name].current_temp_c
        full = tank_is_full(
            config, start, [kw * config.cop for kw in power], config.elec_power_kw * config.cop
        )
        yield from short_runs(name, power, config.min_run_steps, full)
