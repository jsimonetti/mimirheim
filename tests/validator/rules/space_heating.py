"""Rules for space heating heat pumps, SH-01 to SH-03, and for the building model, BTM-01.

BTM-01 covers combined heat pumps too, because the building does not depend on
what heats it.
"""

from collections.abc import Iterator

from mimirheim.config.schema import SpaceHeatingConfig
from mimirheim.core.bundle import SpaceHeatingInputs
from tests.validator.engine import STEP_HOURS, TOLERANCE, Case, Finding, rule
from tests.validator.thermal import off_or_rated, room_findings, short_runs, staged_heat_kw


def _heat_pumps(
    case: Case,
) -> Iterator[tuple[str, SpaceHeatingConfig, SpaceHeatingInputs, list[float]]]:
    """Yield name, configuration, inputs and drawn power per step of each heat pump."""
    for name, config in case.config.space_heating_hps.items():
        if name in case.bundle.space_heating_inputs:
            power = [-setpoint.kw for _, setpoint in case.setpoints(name)]
            yield name, config, case.bundle.space_heating_inputs[name], power


def _heat_kw(config: SpaceHeatingConfig, power: list[float]) -> list[float]:
    """Return the heat that a heat pump gives in each step."""
    if config.stages is not None:
        return [staged_heat_kw(config.stages, kw) for kw in power]
    assert config.cop is not None
    return [kw * config.cop for kw in power]


@rule("SH-01")
def heat_demand_is_met(case: Case) -> Iterator[Finding]:
    """The heat over the horizon is at least ``heat_needed_kwh``.

    A demand of zero means that the heat pump stays off
    (``SpaceHeatingInputs``). With a building model the demand is ignored.
    """
    for name, config, inputs, power in _heat_pumps(case):
        if config.building_thermal is not None:
            continue
        if inputs.heat_needed_kwh == 0:
            for t, kw in enumerate(power):
                if kw > TOLERANCE:
                    yield Finding(f"runs at {kw:.4f} kW without heat demand", t, name)
            continue
        heat = sum(_heat_kw(config, power)) * STEP_HOURS
        if heat < inputs.heat_needed_kwh - TOLERANCE:
            yield Finding(
                f"gives {heat:.4f} kWh of heat, but needs {inputs.heat_needed_kwh} kWh", device=name
            )


@rule("SH-02")
def heat_pump_has_the_power(case: Case) -> Iterator[Finding]:
    """An on/off heat pump is off or at rated power, a staged one off or within its stages.

    The lowest stage above zero is the least a compressor can do, so between
    off and that stage there is nothing (``HeatingStage``, and
    IMPLEMENTATION_DETAILS section 8, "Space heating heat pump model").
    """
    for name, config, _, power in _heat_pumps(case):
        if config.stages is None:
            assert config.elec_power_kw is not None
            yield from off_or_rated(name, power, config.elec_power_kw)
            continue
        lowest, top = config.stages[1].elec_kw, config.stages[-1].elec_kw
        for t, kw in enumerate(power):
            if abs(kw) > TOLERANCE and not lowest - TOLERANCE <= kw <= top + TOLERANCE:
                yield Finding(
                    f"power of {kw:.4f} kW is neither zero nor from {lowest} to {top} kW", t, name
                )


@rule("SH-03")
def heat_pump_runs_for_its_minimum(case: Case) -> Iterator[Finding]:
    """A heat pump that starts keeps running for ``min_run_steps``."""
    for name, config, _, power in _heat_pumps(case):
        yield from short_runs(name, power, config.min_run_steps)


@rule("BTM-01")
def room_stays_comfortable(case: Case) -> Iterator[Finding]:
    """The indoor temperature stays between ``comfort_min_c`` and ``comfort_max_c``."""
    for name, config, inputs, power in _heat_pumps(case):
        if config.building_thermal is not None:
            yield from room_findings(
                config.building_thermal,
                name,
                inputs.current_indoor_temp_c,
                inputs.outdoor_temp_forecast_c,
                _heat_kw(config, power),
            )
    for name, combi in case.config.combi_heat_pumps.items():
        if combi.building_thermal is not None and name in case.bundle.combi_hp_inputs:
            state = case.bundle.combi_hp_inputs[name]
            yield from room_findings(
                combi.building_thermal,
                name,
                state.current_indoor_temp_c,
                state.outdoor_temp_forecast_c,
                [kw * combi.cop_sh for kw in case.internal(name, "space_heating_kw")],
            )
