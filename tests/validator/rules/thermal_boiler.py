"""Rules for thermal boilers: TB-01 to TB-03."""

from collections.abc import Iterator

from mimirheim.config.schema import ThermalBoilerConfig
from tests.validator.connection import excess_with
from tests.validator.engine import TOLERANCE, Case, Finding, rule
from tests.validator.thermal import (
    least_too_cold_k,
    off_or_rated,
    possible_power,
    short_runs,
    tank_findings,
    tank_is_full,
    too_cold_k,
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
    """The water stays between ``min_temp_c`` and ``setpoint_c``, or returns there.

    It may be too cold when something that goes first needs that, but by as little as
    possible. Heat never takes it above ``setpoint_c`` (ADR 0013 of mimirheim).

    A tank is too cold for no reason when another heating plan makes it less cold,
    while the other devices keep their plan and the power above the limits does not
    grow. A room or a window that lost something to the tank is therefore not blamed,
    and neither is a tank that saves room for the sun.
    """
    for name, config, power in _boilers(case):
        start = case.bundle.thermal_boiler_inputs[name].current_temp_c
        possible = possible_power(case, power, config.elec_power_kw)
        yield from tank_findings(
            config,
            name,
            start,
            [kw * config.cop for kw in power],
            [kw * config.cop for kw in possible],
            _least_cold_k(case, config, start, power),
        )


def _least_cold_k(
    case: Case, config: ThermalBoilerConfig, start_c: float, power_kw: list[float]
) -> float:
    """Return the degrees below the minimum, over all steps, that the house cannot prevent."""
    now = too_cold_k(config, start_c, [kw * config.cop for kw in power_kw])
    if start_c < config.min_temp_c or now <= TOLERANCE:
        return now
    excess = [
        (excess_with(case, t, -kw), excess_with(case, t, config.elec_power_kw - kw))
        for t, kw in enumerate(power_kw)
    ]
    actual = [excess_with(case, t, 0.0) or (0.0, 0.0) for t in range(len(power_kw))]
    most = (sum(above[0] for above in actual), sum(above[1] for above in actual))
    return min(now, least_too_cold_k(config, start_c, excess, most))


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
